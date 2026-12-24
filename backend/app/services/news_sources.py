"""Free news search and page fetching — no API key, no AI.

Every web search and article fetch goes through here (via llm_providers):

- search: Bing News RSS (direct publisher links, dated, any query — tickers,
  the market, discovery themes) interleaved with Yahoo Finance's search
  (dated; matches company NAMES, so European listings like HEIA.AS are found
  by "CSCO"). Google News is unusable from the EU: its links land on a
  cookie-consent wall.
- fetch: the page itself over HTTPS, its article text extracted by
  trafilatura. MSN-hosted articles (Bing syndicates many) render with
  JavaScript, so they come from MSN's public content feed instead.

Measured 2026-11-13 on six public tickers: 88% of articles with full text
(52/59), against the 92% the Ollama web-fetch API (used until 2026-11)
managed over the prior 14 days. A page that yields no
text raises ProviderError, and news.aggregate falls back to the snippet.

An article page comes from an address a search feed handed over, so it is
fetched defensively (2026-11-14 review B5): the body is streamed and read
only after the headers say it is a web page of at most ``MAX_PAGE_BYTES``;
redirects are followed by hand, ``MAX_REDIRECTS`` at most; and at every hop
the host must resolve to public internet addresses only (no loopback,
private, link-local, tailnet, unique-local, multicast or reserved ranges),
and the connection then goes to exactly those addresses. The search feeds
and MSN's content feed go to fixed hosts through ``_get`` and keep its
plain read.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, quote_plus, urlparse

import httpcore
import httpx

from app.services.llm_providers import ProviderError, RateLimitError, TransportError

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15.0
MAX_PAGE_BYTES = 3_000_000
MAX_REDIRECTS = 5
MIN_ARTICLE_CHARS = 200
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.8",
}
BING_RSS = "https://www.bing.com/news/search?q={q}&format=rss"
MSN_DETAIL = "https://assets.msn.com/content/view/v2/Detail/{locale}/{id}"
_MSN_RE = re.compile(r"msn\.com/([a-z]{2}-[a-z]{2})/.*?/ar-([A-Za-z0-9]+)")
# Corporate suffixes dropped from a company name before searching: "CSCO
# Holding N.V." searches as "CSCO", "Microsoft Corporation" as "Microsoft".
_SUFFIXES = re.compile(
    r"[,.]?\s+(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|ag|se|sa|"
    r"s\.a|n\.v|nv|a/s|asa|ab|oyj|spa|s\.p\.a|holding|holdings|group|class [a-c])\.?$",
    re.IGNORECASE,
)


def short_name(name: str) -> str:
    """A company name without its legal suffixes ("Iberdrola, S.A." ->
    "Iberdrola")."""
    out = (name or "").strip()
    while True:
        trimmed = _SUFFIXES.sub("", out).strip(" ,.")
        if trimmed == out or not trimmed:
            return out
        out = trimmed


def _check_status(status: int, host: str | None) -> None:
    """Map a non-200 answer to the error class the sweep's retry logic
    reads: 429 passes (RateLimitError), 5xx passes (TransportError), any
    other code means no article (ProviderError)."""
    if status == 429:
        raise RateLimitError(f"{host} is rate-limiting (HTTP 429).")
    if status >= 500:
        raise TransportError(f"{host} answered HTTP {status}.")
    if status != 200:
        raise ProviderError(f"{host} answered HTTP {status}.")


def _get(url: str) -> httpx.Response:
    """A whole answer from one of the fixed feed hosts (Bing, MSN's content
    feed): small, trusted, and read as before."""
    try:
        resp = httpx.get(url, headers=HEADERS, timeout=TIMEOUT_SECONDS, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise TransportError(
            f"Could not reach {urlparse(url).hostname} ({type(exc).__name__})."
        ) from exc
    _check_status(resp.status_code, urlparse(url).hostname)
    return resp


# ---------- search ----------


def _bing(query: str, limit: int) -> list[dict]:
    resp = _get(BING_RSS.format(q=quote_plus(query)))
    try:
        root = ET.fromstring(resp.content)
    except ET.ParseError as exc:
        raise ProviderError("Bing News answered something that isn't RSS.") from exc
    out = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        # Bing wraps each link in a click-tracking redirect; the real one is
        # its url= parameter.
        link = parse_qs(urlparse(link).query).get("url", [link])[0]
        if not link.startswith("http"):
            continue
        published = None
        raw = item.findtext("pubDate")
        if raw:
            try:
                published = parsedate_to_datetime(raw).astimezone(timezone.utc)
            except (TypeError, ValueError):
                published = None
        out.append({
            "title": (item.findtext("title") or "").strip(),
            "url": link,
            "content": (item.findtext("description") or "").strip(),
            "published": published,
        })
        if len(out) >= limit:
            break
    return out


def _yahoo(name: str, limit: int) -> list[dict]:
    """Yahoo Finance news for a company name. Only items whose headline names
    the company are kept: Yahoo's search also returns sector stories (an
    "CSCO" search led with a TSMC piece)."""
    import yfinance as yf

    key = short_name(name).split(" ")[0].lower()
    try:
        items = yf.Search(short_name(name), news_count=limit * 2, max_results=1).news
    except Exception as exc:  # yfinance raises its own types on outages
        raise TransportError(f"Yahoo Finance search failed ({type(exc).__name__}).") from exc
    out = []
    for n in items or []:
        title, link = (n.get("title") or "").strip(), n.get("link") or ""
        if not link.startswith("http") or (len(key) >= 3 and key not in title.lower()):
            continue
        stamp = n.get("providerPublishTime")
        out.append({
            "title": title,
            "url": link,
            "content": "",
            "published": (
                datetime.fromtimestamp(stamp, timezone.utc)
                if isinstance(stamp, (int, float)) else None
            ),
        })
        if len(out) >= limit:
            break
    return out


def search(query: str, max_results: int = 5, name: str | None = None) -> list[dict]:
    """Up to ``max_results`` dated news results [{title, url, content,
    published}] — Bing and Yahoo interleaved, duplicates dropped. With a
    company ``name`` both sources search for the name (cleaner than the
    caller's sentence-style query); without one, Bing alone runs the query
    as given. Raises ProviderError only when every source failed."""
    sources: list[list[dict]] = []
    errors: list[str] = []
    bing_query = f"{short_name(name)} stock" if name else query
    for label, run in (
        ("Bing News", lambda: _bing(bing_query, max_results)),
        ("Yahoo Finance", (lambda: _yahoo(name, max_results)) if name else None),
    ):
        if run is None:
            continue
        try:
            sources.append(run())
        except ProviderError as exc:
            log.warning("news search via %s failed: %s", label, exc)
            errors.append(f"{label}: {exc}")
    if not sources:
        raise TransportError("News search failed — " + "; ".join(errors))
    merged, seen = [], set()
    for i in range(max(len(s) for s in sources)):
        for s in sources:
            if i < len(s) and s[i]["url"] not in seen:
                seen.add(s[i]["url"])
                merged.append(s[i])
    return merged[:max_results]


# ---------- fetch ----------


def _extract(html: str, url: str) -> tuple[str, str]:
    import trafilatura

    text = trafilatura.extract(html, url=url, include_comments=False) or ""
    meta = trafilatura.extract_metadata(html)
    title = (meta.title if meta and meta.title else "") or ""
    return text.strip(), title.strip()


def _resolve(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to, in the resolver's order (an IP
    literal resolves to itself). The one lookup a hop makes: the connection
    then goes to these addresses, so the check and the connect agree."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:  # socket.gaierror is an OSError
        raise TransportError(f"Could not reach {host} (no address).") from exc
    out: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in out:
            out.append(address)
    return out


def _is_public(address: str) -> bool:
    """True for a public internet address only. Refuses loopback, private
    (10/8, 172.16/12, 192.168/16), link-local (169.254/16, fe80::/10), the
    100.64/10 shared range (the tailnet), unique-local IPv6 (fc00::/7, which
    holds Tailscale's fd7a:115c:a1e0::/48), unspecified, multicast and
    reserved, and the IPv4-mapped IPv6 form of each. ``ipaddress`` decides:
    is_global is false for all of these but multicast, checked on its own."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])  # drop an IPv6 zone
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (
        ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_reserved or ip.is_unspecified
    )


def _public_addresses(host: str, port: int) -> list[str]:
    addresses = _resolve(host, port)
    if not addresses or not all(_is_public(a) for a in addresses):
        # The host only: never what it resolved to (the message is stored
        # with the article's fetch failure and shown on the News page).
        raise ProviderError(f"Refused {host}: not a public internet address.")
    return addresses


class _PinnedBackend(httpcore.SyncBackend):
    """Opens a connection only to the addresses its fetch vetted for that
    host (``vetted``: host -> addresses, filled hop by hop), so resolving
    and connecting are one lookup: a DNS server that answers a public
    address first and a private one next never gets the second question. A
    host not vetted yet is resolved and checked here. Addresses are tried
    in the resolver's order, as a plain connect would."""

    def __init__(self, vetted: dict[str, list[str]]):
        self._vetted = vetted

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = self._vetted.get(host) or _public_addresses(host, port)
        last: Exception | None = None
        for address in addresses:
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last = exc
        raise last or httpcore.ConnectError(f"no address for {host}")


class _PinnedTransport(httpx.HTTPTransport):
    """httpx's own transport, its connection pool rebuilt on the pinned
    backend. TLS still verifies the certificate against the URL's host name
    (httpcore uses the origin's name for SNI), and cookies and Host stay the
    URL's, so a page reads exactly as before. httpx builds the pool in
    __init__ and offers no hook for the network backend, hence the swap of
    ``_pool``; should a later httpx rename it, the per-hop check in
    ``_read_page`` still runs and test_the_connection_goes_to_the_vetted_address
    fails. A transport given to a Client also means no proxy from the
    environment, which suits a check on where the connection goes."""

    def __init__(self, vetted: dict[str, list[str]]):
        super().__init__()
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            network_backend=_PinnedBackend(vetted),
        )


def _transport(vetted: dict[str, list[str]]) -> httpx.BaseTransport:
    return _PinnedTransport(vetted)


def _vet(url: httpx.URL, vetted: dict[str, list[str]]) -> str:
    """Check one hop before its request: http or https, and a host whose
    every address is public (looked up once per host per fetch). Returns the
    host (ASCII) for messages."""
    if url.scheme not in ("http", "https"):
        raise ProviderError(f"Not a web address ({url.scheme or 'no scheme'}).")
    host = url.raw_host.decode("ascii")
    if not host:
        raise ProviderError("Not a web address (no host).")
    if host not in vetted:
        vetted[host] = _public_addresses(host, url.port or (443 if url.scheme == "https" else 80))
    return host


def _decode(body: bytes, resp: httpx.Response) -> str:
    """The page text exactly as ``resp.text`` gave it: the charset the
    Content-Type header declares when Python knows it, else UTF-8 with
    undecodable bytes replaced (httpx 0.28 does no detection). A
    ``<meta charset>`` in the page is left to trafilatura, as before."""
    return body.decode(resp.encoding or "utf-8", errors="replace")


def _read_page(url: str) -> tuple[str, str]:
    """(text, final URL) of the web page behind ``url``, redirects followed
    by hand. Every hop is vetted (``_vet``) before its request and connects
    only to the vetted addresses. The type and a stated Content-Length are
    checked from the headers before any of the body is read; the body
    streams in and stops once past MAX_PAGE_BYTES. The cap counts decoded
    bytes: a compressed answer can still unpack one network chunk (64 KB)
    to tens of MB before the check sees it, which bounds rather than
    prevents a compression bomb."""
    vetted: dict[str, list[str]] = {}
    try:
        current = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise ProviderError("Not a web address.") from exc
    with httpx.Client(transport=_transport(vetted), headers=HEADERS, timeout=TIMEOUT_SECONDS) as client:
        for hop in range(MAX_REDIRECTS + 1):
            host = _vet(current, vetted)
            try:
                with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        if hop == MAX_REDIRECTS:
                            raise ProviderError(f"Too many redirects (more than {MAX_REDIRECTS}).")
                        if "location" not in resp.headers:
                            # httpx calls every 3xx a redirect, a 304 or a bare
                            # 302 too. Nowhere to go is a failed fetch; the
                            # KeyError it used to be stopped the whole sweep.
                            raise ProviderError(
                                f"{host} answered HTTP {resp.status_code} without an address."
                            )
                        try:
                            current = current.join(resp.headers["location"])
                        except httpx.InvalidURL as exc:
                            raise ProviderError(f"{host} redirects to an unreadable address.") from exc
                        continue
                    _check_status(resp.status_code, host)
                    ctype = resp.headers.get("content-type", "")
                    if "html" not in ctype and "xml" not in ctype:
                        raise ProviderError(f"Not a web page ({ctype.split(';')[0] or 'unknown type'}).")
                    length = resp.headers.get("content-length", "").strip()
                    if length.isdigit() and int(length) > MAX_PAGE_BYTES:
                        raise ProviderError("Page too large to read.")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body += chunk
                        if len(body) > MAX_PAGE_BYTES:
                            raise ProviderError("Page too large to read.")
                    return _decode(bytes(body), resp), str(current)
            except httpx.HTTPError as exc:
                raise TransportError(f"Could not reach {host} ({type(exc).__name__}).") from exc
    raise AssertionError("unreachable: the loop returns or raises")  # pragma: no cover


def fetch(url: str) -> dict:
    """The article behind ``url``: {title, content, links}. Raises
    TransportError/RateLimitError for a passing failure (timeout, 429, 5xx),
    ProviderError when the page has no readable article (blocked, gone,
    JavaScript-only, a teaser, not a web page, too large, too many
    redirects, or an address that is not on the public internet)."""
    msn = _MSN_RE.search(url)
    if msn:
        resp = _get(MSN_DETAIL.format(locale=msn[1], id=msn[2]))
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError("MSN's content feed answered something unreadable.") from exc
        text, _ = _extract(f"<html><body>{data.get('body') or ''}</body></html>", url)
        title = (data.get("title") or "").strip()
    else:
        html, final_url = _read_page(url)
        text, title = _extract(html, final_url)
    if len(text) < MIN_ARTICLE_CHARS:
        raise ProviderError("The page has no readable article text.")
    return {"title": title, "content": text, "links": []}
