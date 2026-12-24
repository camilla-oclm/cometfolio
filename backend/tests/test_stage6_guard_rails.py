"""Stage 6 of the 2026-11-14 action plan: guard rails and visibility.

B7 a trusted-host check and private data files; B5 article pages streamed,
capped and never fetched from a private address; B3 unreadable plan meters
are visible and can pause the sweep; F3 the System card's /api/status keys;
F7 the backup download; C8 the Advisor page's shared scored record and the
Discovery list without its research text.

Generic tickers and made-up figures only; nothing here starts the Claude
CLI or touches the network.
"""
import ipaddress
import json
import os
import re
import sqlite3
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import httpcore
import httpx
import pytest
from fastapi.testclient import TestClient

from app import database, models
from app.main import app
from app.models import Setting
from app.routers.settings import SettingsUpdate, read_settings, update_settings
from app.services import backup_download, claude_cli, maintenance, news_sources
from app.services.llm_providers import ProviderError, RateLimitError, TransportError

client = TestClient(app)
HOSTS_ENV = "PORTFOLIO_ALLOWED_HOSTS"


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# ---------- B7: the trusted-host check ----------


def test_without_a_host_list_only_this_machine_is_answered(monkeypatch):
    monkeypatch.delenv(HOSTS_ENV, raising=False)
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
    for host in ("127.0.0.1:8000", "localhost", "[::1]:8000"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_an_empty_host_list_allows_any_host(monkeypatch):
    monkeypatch.setenv(HOSTS_ENV, " , ")
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 200


@pytest.mark.parametrize(
    "host",
    [
        "pi.example.ts.net",
        "pi.example.ts.net:443",
        "PI.Example.TS.net",
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost",
        "localhost:5173",
        "[::1]:8000",
    ],
)
def test_listed_hosts_pass_with_or_without_a_port(monkeypatch, host):
    monkeypatch.setenv(HOSTS_ENV, "pi.example.ts.net, 127.0.0.1,LOCALHOST,::1")
    assert client.get("/api/health", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8000", "127.0.0.2", "localhost.evil.example", ""]
)
def test_other_hosts_are_refused_before_anything_runs(monkeypatch, host):
    monkeypatch.setenv(HOSTS_ENV, "pi.example.ts.net,127.0.0.1,localhost")
    r = client.get("/api/health", headers={"Host": host})
    assert r.status_code == 400
    assert r.json() == {"detail": "Invalid host header"}
    # A write is refused the same way, before the cross-site guard or a route.
    assert client.post("/api/orchestrator/stop", headers={"Host": host}).status_code == 400


def test_the_cross_site_write_guard_still_works_behind_the_host_check(monkeypatch):
    monkeypatch.setenv(HOSTS_ENV, "testserver,127.0.0.1")
    target = "/api/orchestrator/stop"
    r = client.post(target, headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post(target, headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"})
    assert r.status_code not in (400, 403)


def test_the_host_check_is_the_outermost_middleware():
    from app.main import AllowedHostsMiddleware

    assert app.user_middleware[0].cls is AllowedHostsMiddleware


def test_the_unit_and_run_sh_set_the_host_list():
    root = Path(__file__).resolve().parents[2]
    unit = (root / "deploy" / "portfolio.service").read_text()
    assert (
        "Environment=PORTFOLIO_ALLOWED_HOSTS=my-pi.example.ts.net,127.0.0.1,localhost"
        in unit.splitlines()
    )
    run = (root / "run.sh").read_text()
    assert 'PORTFOLIO_ALLOWED_HOSTS="${PORTFOLIO_ALLOWED_HOSTS-127.0.0.1,localhost}"' in run


# ---------- B7: private data files ----------


def test_a_fresh_database_and_its_sidecars_are_private(tmp_path):
    database.secure_data_dir(tmp_path)
    db = tmp_path / "portfolio.db"
    assert db.exists() and db.stat().st_size == 0
    assert _mode(db) == 0o600
    # SQLite gives the -wal / -shm files the database file's own mode.
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    for suffix in ("-wal", "-shm"):
        side = tmp_path / f"portfolio.db{suffix}"
        assert side.exists() and _mode(side) == 0o600
    conn.close()


def test_existing_files_are_tightened_at_startup(tmp_path):
    db = tmp_path / "portfolio.db"
    for p in (db, tmp_path / "portfolio.db-wal", tmp_path / "portfolio.db-shm"):
        p.write_bytes(b"")
        os.chmod(p, 0o644)
    backups = tmp_path / "backups"
    backups.mkdir()
    os.chmod(backups, 0o775)
    old = backups / "portfolio-2026-11-01.db"
    old.write_bytes(b"x")
    os.chmod(old, 0o644)

    database.secure_data_dir(tmp_path)

    for p in (db, tmp_path / "portfolio.db-wal", tmp_path / "portfolio.db-shm", old):
        assert _mode(p) == 0o600, p.name
    assert _mode(backups) == 0o700
    assert old.read_bytes() == b"x"  # tightened, never rewritten or renamed


def test_init_db_secures_the_data_folder_first(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DATA_DIR", tmp_path)
    seen = []
    monkeypatch.setattr(database, "secure_data_dir", lambda *a: seen.append(a))

    class Stop(Exception):
        pass

    def stop(*_a, **_k):
        raise Stop

    monkeypatch.setattr("alembic.command.upgrade", stop)
    with pytest.raises(Stop):
        database.init_db()
    assert seen == [()]


def test_the_nightly_backup_and_its_folder_are_private(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    conn = sqlite3.connect(tmp_path / "portfolio.db")
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()
    old = os.umask(0o022)  # the service's default umask: no UMask= in the unit needed
    try:
        target = tmp_path / "backups" / "portfolio-2026-11-15.db"
        maintenance.backup_db(target)
    finally:
        os.umask(old)
    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700


# ---------- B5: article pages are streamed, capped and never private ----------

# Distinct paragraphs: trafilatura drops repeated text as boilerplate.
ARTICLE = "<html><head><title>Acme beats</title></head><body><article><h1>Acme beats</h1>" + "".join(
    f"<p>Paragraph {i}: Acme Widgets reported revenue well ahead of what analysts expected "
    f"in segment {i}, and management raised its outlook for the full year by {i} points.</p>"
    for i in range(1, 7)) + "</article></body></html>"

# Public addresses for the stubbed resolver; nothing ever connects to them.
PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"
NAMES = {
    "news.example.com": [PUBLIC_V4, PUBLIC_V6],
    "localhost": ["127.0.0.1", "::1"],
    "mixed.example.org": [PUBLIC_V4, "10.0.0.5"],
    "tailnet.example.org": ["100.101.102.103"],
}


class _Body(httpx.SyncByteStream):
    """A response body that records how much of it was read."""

    def __init__(self, chunks):
        self._chunks = chunks
        self.read = 0

    def __iter__(self):
        for chunk in self._chunks:
            self.read += len(chunk)
            yield chunk


@pytest.fixture
def web(monkeypatch):
    """Route fetch() through an httpx.MockTransport and a fixed resolver.
    ``routes`` maps a URL to a Response; ``requests`` records every URL
    asked for, ``lookups`` every name resolved. An IP literal resolves to
    itself, an unknown name fails as a lookup does."""
    state = {"routes": {}, "requests": [], "lookups": []}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        state["requests"].append(url)
        answer = state["routes"].get(url)
        return answer if answer is not None else httpx.Response(404, headers={"content-type": "text/html"})

    def resolve(host, port):
        state["lookups"].append(host)
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        if host in NAMES:
            return NAMES[host]
        raise TransportError(f"Could not resolve {host}.")

    monkeypatch.setattr(news_sources, "_transport", lambda vetted: httpx.MockTransport(handler))
    monkeypatch.setattr(news_sources, "_resolve", resolve)
    return state


def _html(text: str = ARTICLE, ctype: str = "text/html; charset=utf-8"):
    return httpx.Response(200, headers={"content-type": ctype}, content=text.encode())


def _redirect(to: str, status: int = 302):
    return httpx.Response(status, headers={"location": to})


def test_a_page_is_read_and_extracted(web):
    web["routes"]["https://news.example.com/acme"] = _html()
    page = news_sources.fetch("https://news.example.com/acme")
    assert "raised its outlook" in page["content"] and page["title"] == "Acme beats"
    assert web["lookups"] == ["news.example.com"]  # one lookup for one hop


def test_a_non_html_type_is_refused_before_the_body_is_read(web):
    body = _Body([b"%PDF-1.7 " * 1000])
    web["routes"]["https://news.example.com/report.pdf"] = httpx.Response(
        200, headers={"content-type": "application/pdf"}, stream=body
    )
    with pytest.raises(ProviderError, match=r"Not a web page \(application/pdf\)"):
        news_sources.fetch("https://news.example.com/report.pdf")
    assert body.read == 0


def test_a_big_content_length_is_refused_without_reading(web):
    body = _Body([b"<p>x</p>" * 100])
    web["routes"]["https://news.example.com/huge"] = httpx.Response(
        200,
        headers={"content-type": "text/html", "content-length": str(news_sources.MAX_PAGE_BYTES + 1)},
        stream=body,
    )
    with pytest.raises(ProviderError, match="Page too large to read"):
        news_sources.fetch("https://news.example.com/huge")
    assert body.read == 0


def test_a_body_past_the_cap_stops_at_the_cap(web):
    chunk = b"<p>" + b"a" * (256 * 1024 - 7) + b"</p>"

    def endless():
        while True:
            yield chunk

    body = _Body(endless())
    web["routes"]["https://news.example.com/endless"] = httpx.Response(
        200, headers={"content-type": "text/html"}, stream=body
    )
    with pytest.raises(ProviderError, match="Page too large to read"):
        news_sources.fetch("https://news.example.com/endless")
    # It stopped at the first chunk past the cap instead of reading on.
    assert news_sources.MAX_PAGE_BYTES < body.read <= news_sources.MAX_PAGE_BYTES + len(chunk)


def test_a_chain_of_five_redirects_works_and_six_fails(web):
    base = "https://news.example.com/r"
    for i in range(5):
        # Relative and absolute Locations alike.
        web["routes"][f"{base}{i}"] = _redirect(f"/r{i + 1}" if i % 2 else f"{base}{i + 1}")
    web["routes"][f"{base}5"] = _html()
    page = news_sources.fetch(f"{base}0")  # r0 -> r1 -> ... -> r5: five redirects
    assert "raised its outlook" in page["content"]
    assert web["requests"] == [f"{base}{i}" for i in range(6)]

    web["requests"].clear()
    web["routes"][f"{base}5"] = _redirect(f"{base}6")
    web["routes"][f"{base}6"] = _html()
    with pytest.raises(ProviderError, match="Too many redirects"):
        news_sources.fetch(f"{base}0")
    assert f"{base}6" not in web["requests"]


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:8000/api/status",  # loopback
        "http://10.1.2.3/",  # private
        "http://172.16.5.4/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",  # link-local
        "http://[fe80::1]/",
        "http://100.101.102.103/",  # CGNAT 100.64.0.0/10: the tailnet
        "http://[fd7a:115c:a1e0::1]/",  # IPv6 unique-local (Tailscale's range)
        "http://[::ffff:127.0.0.1]/",  # IPv4-mapped loopback
        "http://[::ffff:10.0.0.1]/",
        "http://[::1]/",
        "http://0.0.0.0/",  # unspecified
        "http://224.0.0.251/",  # multicast
        "http://[ff02::1]/",
        "http://240.0.0.1/",  # reserved
        "http://localhost:8000/",
        "http://mixed.example.org/",  # one public and one private address
        "http://tailnet.example.org/",
    ],
)
def test_a_redirect_to_a_refused_address_is_refused(web, target):
    web["routes"]["https://news.example.com/go"] = _redirect(target)
    web["routes"][target] = _html()
    with pytest.raises(ProviderError, match="not a public internet address") as err:
        news_sources.fetch("https://news.example.com/go")
    assert not isinstance(err.value, TransportError)  # "no article", not a passing failure
    assert target not in web["requests"]
    # The message names the host only, never an address it resolved to.
    assert "10.0.0.5" not in str(err.value)
    if "tailnet" in target:
        assert "100.101" not in str(err.value)


def test_the_first_address_is_vetted_too(web):
    with pytest.raises(ProviderError, match="not a public internet address"):
        news_sources.fetch("http://localhost:8000/api/backup/download")
    assert web["requests"] == []


@pytest.mark.parametrize("target", ["file:///etc/passwd", "ftp://news.example.com/a", "gopher://x/"])
def test_a_non_web_scheme_is_refused(web, target):
    web["routes"]["https://news.example.com/go"] = _redirect(target)
    with pytest.raises(ProviderError, match="Not a web address"):
        news_sources.fetch("https://news.example.com/go")
    assert len(web["requests"]) == 1


def test_the_address_check_itself():
    for ip in (PUBLIC_V4, PUBLIC_V6, "1.1.1.1", "2a00:1450:4001:80b::200e"):
        assert news_sources._is_public(ip), ip
    for ip in ("127.0.0.1", "10.0.0.1", "100.64.0.1", "fd7a:115c:a1e0::1", "::ffff:192.168.0.1",
               "fe80::1%eth0", "255.255.255.255", "::", "not an address"):
        assert not news_sources._is_public(ip), ip


def test_a_latin1_page_declared_in_the_header_reads_right(web):
    text = ARTICLE.replace("Acme Widgets", "Zürich Café Widgets")
    web["routes"]["https://news.example.com/latin"] = httpx.Response(
        200, headers={"content-type": "text/html; charset=ISO-8859-1"}, content=text.encode("latin-1")
    )
    page = news_sources.fetch("https://news.example.com/latin")
    assert "Zürich Café Widgets" in page["content"]


def test_a_page_with_no_charset_decodes_as_httpx_text_did(web):
    text = ARTICLE.replace("Acme Widgets", "Zürich Widgets")
    raw = text.encode("utf-8")
    web["routes"]["https://news.example.com/plain"] = httpx.Response(
        200, headers={"content-type": "text/html"}, content=raw
    )
    page = news_sources.fetch("https://news.example.com/plain")
    assert "Zürich Widgets" in page["content"]
    # The very text resp.text gave the old code, latin-1 bytes included.
    for body, ctype in ((raw, "text/html"), ("café".encode("latin-1"), "text/html"),
                        ("café".encode("latin-1"), "text/html; charset=latin-1"),
                        (raw, "text/html; charset=no-such-codec")):
        headers = {"content-type": ctype}
        expected = httpx.Response(200, headers=headers, content=body).text
        streamed = httpx.Response(200, headers=headers, stream=_Body([body]))
        assert news_sources._decode(body, streamed) == expected


def test_status_codes_keep_their_error_classes(web):
    web["routes"]["https://news.example.com/429"] = httpx.Response(429)
    web["routes"]["https://news.example.com/503"] = httpx.Response(503)
    web["routes"]["https://news.example.com/403"] = httpx.Response(403)
    with pytest.raises(RateLimitError):
        news_sources.fetch("https://news.example.com/429")
    with pytest.raises(TransportError):
        news_sources.fetch("https://news.example.com/503")
    with pytest.raises(ProviderError) as err:
        news_sources.fetch("https://news.example.com/403")
    assert not isinstance(err.value, TransportError)


def test_the_connection_goes_to_the_vetted_address(monkeypatch):
    """Resolve once, connect to what was vetted: a DNS server that answers a
    public address to the check and a private one to a second lookup never
    gets that second lookup. The real transport runs; only the socket
    connect is stubbed."""
    lookups, connects = [], []

    def resolve(host, port):
        lookups.append(host)
        return [PUBLIC_V6, PUBLIC_V4] if len(lookups) == 1 else ["127.0.0.1"]

    def no_connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        connects.append((host, port))
        raise httpcore.ConnectError("stubbed: no network in tests")

    monkeypatch.setattr(news_sources, "_resolve", resolve)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", no_connect)
    with pytest.raises(TransportError, match="Could not reach news.example.com"):
        news_sources.fetch("https://news.example.com/acme")
    assert lookups == ["news.example.com"]
    # Every vetted address is tried in the resolver's order, and nothing else.
    assert connects == [(PUBLIC_V6, 443), (PUBLIC_V4, 443)]


def test_a_host_not_vetted_before_the_connect_is_vetted_there(monkeypatch):
    connects = []
    monkeypatch.setattr(news_sources, "_resolve", lambda host, port: ["192.168.1.2"])
    monkeypatch.setattr(
        httpcore.SyncBackend, "connect_tcp",
        lambda self, host, port, **kw: connects.append(host),
    )
    backend = news_sources._PinnedBackend({})
    with pytest.raises(ProviderError, match="not a public internet address"):
        backend.connect_tcp("intranet.example", 80)
    assert connects == []


# ---------- B3: unreadable plan meters are visible, and can pause the sweep ----------

USAGE_FIXTURE = (Path(__file__).parent / "fixtures" / "claude_usage_2.1.325.txt").read_text()
UNPARSEABLE_USAGE = "Plan usage\n  Session ▓▓▓░░ 23%  (resets in 2h)\n  Week ▓▓░░░ 41%\n"
PLAN_LOGIN = {"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "max"}


@pytest.fixture
def fake_cli(monkeypatch):
    """A stand-in for the claude CLI's three local commands; ``state`` picks
    what /usage prints and what `auth status` says. Nothing real starts."""
    state = {"usage": USAGE_FIXTURE, "auth": dict(PLAN_LOGIN), "calls": []}

    def run(cmd, **kwargs):
        state["calls"].append(cmd[1:])
        if cmd[1:] == ["--version"]:
            out = "2.1.325 (Claude Code)\n"
        elif cmd[1:3] == ["auth", "status"]:
            out = json.dumps(state["auth"])
        elif cmd[1:3] == ["-p", "/usage"]:
            out = state["usage"]
        else:
            pytest.fail(f"unexpected CLI call {cmd[1:]}")
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(claude_cli, "binary", lambda: "/fake/claude")
    monkeypatch.setattr(claude_cli.subprocess, "run", run)
    return state


class _FrozenNow(datetime):
    @classmethod
    def now(cls, tz=None):
        moment = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
        return moment if tz is None else moment.astimezone(tz)


def test_todays_usage_wording_parses(monkeypatch):
    monkeypatch.setattr(claude_cli, "datetime", _FrozenNow)
    u = claude_cli.parse_usage(USAGE_FIXTURE)
    assert u["session_pct"] == 23 and u["week_pct"] == 41
    # 5:30pm and 10am in Paris (UTC+1 in November); the week's reset has no minutes.
    assert u["session_resets_at"] == "2026-11-15T16:30:00+00:00"
    assert u["week_resets_at"] == "2026-11-16T09:00:00+00:00"


def test_status_says_the_meters_were_read(fake_cli):
    out = claude_cli.status()
    assert out["plan_meters"] == "readable"
    assert out["usage"]["session_pct"] == 23


def test_status_says_the_meters_cannot_be_read(fake_cli):
    fake_cli["usage"] = UNPARSEABLE_USAGE
    out = claude_cli.status()
    assert out["plan_meters"] == "unreadable" and out["usage"] is None


@pytest.mark.parametrize(
    "auth",
    [
        {"loggedIn": False},
        {"loggedIn": True, "authMethod": "apiKey"},
        {"loggedIn": True, "authMethod": "api_key", "apiKeySource": "ANTHROPIC_API_KEY"},
    ],
)
def test_status_says_not_applicable_without_a_plan_login(fake_cli, auth):
    fake_cli["auth"] = auth
    fake_cli["usage"] = "Logged in with an API key: no plan limits"
    assert claude_cli.status()["plan_meters"] == "not_applicable"


def test_status_says_not_applicable_when_the_cli_is_not_installed(monkeypatch):
    monkeypatch.setattr(claude_cli, "binary", lambda: None)
    assert claude_cli.status()["plan_meters"] == "not_applicable"


def test_a_plan_login_without_a_plan_name_still_counts_as_a_plan(fake_cli):
    """When unsure, warn: a sign-in that names no plan but no API key either
    (say a long-lived token) is treated as a plan, so an unreadable meter
    shows instead of passing as "not applicable"."""
    fake_cli["auth"] = {"loggedIn": True, "authMethod": "oauth_token"}
    fake_cli["usage"] = UNPARSEABLE_USAGE
    assert claude_cli.status()["plan_meters"] == "unreadable"


def test_the_guard_switch_off_never_blocks_on_unreadable_meters(fake_cli):
    fake_cli["usage"] = UNPARSEABLE_USAGE
    claude_cli.check_budget(80, 85)
    claude_cli.check_budget(80, 85, pause_unreadable=False)


def test_the_guard_switch_on_pauses_when_the_meters_cannot_be_read(fake_cli):
    from app.services import news_sweep

    fake_cli["usage"] = UNPARSEABLE_USAGE
    with pytest.raises(RateLimitError) as err:
        claude_cli.check_budget(80, 85, pause_unreadable=True)
    assert "can't be read" in str(err.value) and "Settings" in str(err.value)
    # Longer than the sweep's give-up window: the run pauses at once with
    # this message instead of backing off for nothing.
    assert err.value.retry_after > news_sweep.THROTTLE_GIVE_UP_SECONDS


def test_the_guard_switch_on_lets_readable_meters_and_non_plans_through(fake_cli):
    claude_cli.check_budget(80, 85, pause_unreadable=True)  # 23% / 41%: under the lines
    claude_cli._usage_cache = None
    claude_cli._status_cache = None
    fake_cli["auth"] = {"loggedIn": True, "authMethod": "apiKey"}
    fake_cli["usage"] = "Logged in with an API key: no plan limits"
    claude_cli.check_budget(80, 85, pause_unreadable=True)  # not applicable never pauses


def test_the_sweep_pauses_at_once_with_the_unreadable_reason(fake_cli, monkeypatch):
    from app.services import news, news_sweep

    fake_cli["usage"] = UNPARSEABLE_USAGE
    with database.SessionLocal() as db:  # the sweep's own sessions read this one
        db.add(Setting(key="claude_guard_pause_unreadable", value="1"))
        db.commit()
    calls = []
    monkeypatch.setattr(news, "aggregate", lambda db, t: calls.append(t) or {
        "found": 0, "added": 0, "failed": 0})
    monkeypatch.setattr(news, "analyze", lambda db, t: pytest.fail("analyzed past the guard"))
    news_sweep._stop.clear()
    news_sweep._pause.clear()
    news_sweep._init_state(["AAA", "BBB"], "claude-haiku-5-5", "medium")
    try:
        news_sweep._process()
        snap = news_sweep.snapshot()
        assert snap["state"] == "paused_rate_limited"
        assert "plan meters can't be read" in snap["message"]
        assert calls == ["AAA"]
    finally:
        news_sweep._pause.clear()
        news_sweep._state = news_sweep.SweepState()


def test_the_pause_switch_round_trips_through_settings(db_session):
    assert read_settings(db_session).claude_guard_pause_unreadable is False
    out = update_settings(SettingsUpdate(claude_guard_pause_unreadable=True), db_session)
    assert out.claude_guard_pause_unreadable is True
    assert read_settings(db_session).claude_guard_pause_unreadable is True
    assert db_session.get(Setting, "claude_guard_pause_unreadable").value == "1"
    out = update_settings(SettingsUpdate(claude_guard_pause_unreadable=False), db_session)
    assert out.claude_guard_pause_unreadable is False
    # Other updates leave it alone.
    update_settings(SettingsUpdate(claude_guard_pause_unreadable=True), db_session)
    assert update_settings(SettingsUpdate(llm_enabled=True), db_session).claude_guard_pause_unreadable


def test_check_budget_passes_the_pause_switch(db_session, monkeypatch):
    from app.services import llm_providers

    seen = []
    monkeypatch.setattr(
        claude_cli, "check_budget",
        lambda s, w, pause_unreadable=False: seen.append((s, w, pause_unreadable)),
    )
    llm_providers.check_budget(db_session)
    db_session.add(Setting(key="claude_guard_pause_unreadable", value="1"))
    db_session.commit()
    llm_providers.check_budget(db_session)
    assert seen == [(80, 85, False), (80, 85, True)]


# ---------- F3: what /api/status gives the System card ----------

# Every key /api/status had before the System card: scripts, a
# skills and the pages read them, so they all stay.
STATUS_KEYS_BEFORE = {
    "version", "quote_ttl_seconds", "history_ttl_seconds", "info_ttl_seconds",
    "refresh_interval_seconds", "last_quote_fetch", "last_history_fetch", "last_info_fetch",
    "last_background_refresh", "last_snapshot", "last_backup", "macro_calendar_ends",
    "last_alert_check", "last_alert_push", "alert_push_error", "llm_busy", "price_store_rows",
    "price_store_rewrites", "price_store_fills", "daily_frame_gaps", "price_store_prune",
    "server_time",
}


def test_status_keeps_its_keys_and_adds_the_system_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    body = client.get("/api/status").json()
    assert STATUS_KEYS_BEFORE <= set(body)
    # Stage 6's two keys, and stage 9's daily dividend and split read.
    assert set(body) - STATUS_KEYS_BEFORE == {
        "started_at", "last_backup_bytes", "last_dividend_check", "dividend_check_failed",
    }
    started = datetime.fromisoformat(body["started_at"])
    assert started.tzinfo is not None and started <= datetime.fromisoformat(body["server_time"])
    assert body["last_backup"] is None and body["last_backup_bytes"] is None


def test_status_reports_the_newest_backups_size(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "portfolio-2026-11-13.db").write_bytes(b"x" * 10)
    (backups / "portfolio-2026-11-14.db").write_bytes(b"x" * 1234)
    (backups / "predeploy-20261115-090000.db").write_bytes(b"x" * 99999)  # not a nightly one
    body = client.get("/api/status").json()
    assert body["last_backup"] == "2026-11-14" and body["last_backup_bytes"] == 1234


def test_status_never_starts_the_claude_cli(monkeypatch):
    """A monitor polls /api/status: the System card's plan-meter row comes
    from the Settings page's own claude-status call, not from here."""
    monkeypatch.setattr(claude_cli.subprocess, "run", lambda *a, **k: pytest.fail("CLI started"))
    assert client.get("/api/status").status_code == 200


# ---------- F7: download a backup ----------

@pytest.fixture
def live_db(tmp_path, monkeypatch):
    """A data folder holding a database with the app's schema and one made-up
    transaction, as the download's source."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    engine = create_engine(f"sqlite:///{data / 'portfolio.db'}")
    database.Base.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(models.Transaction(ticker="ZZZT", type=models.TxType.BUY, quantity=3, price=12.5,
                                 date=datetime(2026, 11, 2).date()))
        s.commit()
    engine.dispose()
    monkeypatch.setattr(backup_download, "DATA_DIR", data)
    return data


def _leftovers(data):
    return sorted(p.name for p in data.iterdir() if p.name.startswith("portfolio.db-"))


SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}


def test_the_download_is_a_gzipped_snapshot_that_passes_integrity(live_db, tmp_path):
    import gzip

    r = client.get("/api/backup/download", headers=SAME_ORIGIN)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/gzip"
    assert re.fullmatch(
        r'attachment; filename="portfolio-backup-\d{8}-\d{6}\.db\.gz"', r.headers["content-disposition"]
    )
    assert "content-encoding" not in r.headers  # sent as is, not gzipped again
    out = tmp_path / "downloaded.db"
    out.write_bytes(gzip.decompress(r.content))
    conn = sqlite3.connect(out)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT ticker, quantity FROM transactions").fetchall() == [("ZZZT", 3.0)]
    finally:
        conn.close()
    # Nothing left behind, nothing new among the backups.
    assert _leftovers(live_db) == []
    assert list((live_db / "backups").iterdir()) == []


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none", "", None])
def test_the_download_is_same_origin_only(live_db, site):
    headers = {} if site is None else {"Sec-Fetch-Site": site}
    r = client.get("/api/backup/download", headers=headers)
    assert r.status_code == 403
    assert _leftovers(live_db) == []


def test_one_download_at_a_time(live_db):
    assert backup_download._busy.acquire(blocking=False)
    try:
        r = client.get("/api/backup/download", headers=SAME_ORIGIN)
        assert r.status_code == 409
    finally:
        backup_download._busy.release()
    assert client.get("/api/backup/download", headers=SAME_ORIGIN).status_code == 200


def test_a_failed_snapshot_leaves_nothing_and_frees_the_slot(live_db, monkeypatch):
    def broken(source, dst):
        dst.write_bytes(b"half a database")
        raise sqlite3.DatabaseError("integrity_check failed")

    monkeypatch.setattr(maintenance, "snapshot_db", broken)
    with pytest.raises(sqlite3.DatabaseError):
        backup_download.prepare()
    assert _leftovers(live_db) == []
    assert backup_download._busy.acquire(blocking=False)  # the slot was freed
    backup_download._busy.release()


def _prepared_download(live_db, monkeypatch):
    # Small chunks, so the send is cut off with most of the file unsent.
    resp = backup_download.prepare()
    resp.chunk_size = 1024
    (gz,) = [p for p in live_db.iterdir() if p.name.startswith("portfolio.db-download-")]
    assert _mode(gz) == 0o600  # private while it exists
    assert gz.stat().st_size > 4 * resp.chunk_size
    return resp, gz


def _scope(spec_version: str) -> dict:
    return {
        "type": "http", "method": "GET", "path": "/api/backup/download", "headers": [],
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "extensions": {"http.response.pathsend": {}},  # must not be used
    }


def test_a_download_cut_off_mid_way_leaves_nothing(live_db, monkeypatch):
    """The client goes away after the first chunk, the two ways an ASGI
    server reports it: a disconnect message (Starlette then stops the send)
    or, from ASGI 2.4, a send that raises. Either way the temp file goes and
    the slot is freed."""
    import anyio

    for spec_version in ("2.3", "2.4"):
        resp, gz = _prepared_download(live_db, monkeypatch)
        sent = []
        first_chunk = anyio.Event()

        async def send(message):
            sent.append(message["type"])
            if message["type"] == "http.response.body":
                if spec_version == "2.4":
                    raise OSError("client went away")
                first_chunk.set()
                await anyio.sleep(0.05)

        async def receive():
            await first_chunk.wait()
            return {"type": "http.disconnect"}

        async def run():
            if spec_version == "2.4":
                with pytest.raises(OSError):
                    await resp(_scope(spec_version), receive, send)
            else:
                await resp(_scope(spec_version), receive, send)

        anyio.run(run)
        assert sent[0] == "http.response.start" and "http.response.pathsend" not in sent
        assert 1 <= sent.count("http.response.body") < 4, spec_version
        assert not gz.exists() and _leftovers(live_db) == [], spec_version
        assert backup_download._busy.acquire(blocking=False), spec_version
        backup_download._busy.release()


def test_leftovers_of_a_crash_are_removed_at_startup(live_db):
    (live_db / "portfolio.db-download-abc.gz").write_bytes(b"x")
    (live_db / "portfolio.db-download-abc.snapshot-journal").write_bytes(b"x")
    backup_download.remove_leftovers()
    assert _leftovers(live_db) == []
    assert (live_db / "portfolio.db").exists()  # the database itself is untouched


def test_a_downloaded_file_restores_with_the_restore_script(live_db, tmp_path):
    """The restore drill: deploy/restore_db.py takes the downloaded .db.gz
    as it is, into a throwaway data folder."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "restore_db", Path(__file__).resolve().parents[2] / "deploy" / "restore_db.py"
    )
    restore_db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(restore_db)

    r = client.get("/api/backup/download", headers=SAME_ORIGIN)
    name = re.search(r'filename="([^"]+)"', r.headers["content-disposition"])[1]
    target = tmp_path / "restore-here"
    (target / "backups").mkdir(parents=True)
    conn = sqlite3.connect(target / "portfolio.db")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.commit()
    conn.close()
    (target / "backups" / name).write_bytes(r.content)

    log = restore_db.restore(target, name)
    assert any("integrity ok" in line for line in log)
    conn = sqlite3.connect(target / "portfolio.db")
    try:
        assert conn.execute("SELECT ticker FROM transactions").fetchall() == [("ZZZT",)]
    finally:
        conn.close()


# ---------- C8: the write generation behind the shared scored record ----------


@pytest.fixture
def mem_session(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    # A file, not :memory:, which would be a separate empty database per thread.
    engine = create_engine(f"sqlite:///{tmp_path / 'gen.db'}", connect_args={"check_same_thread": False})
    database.Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()


def _bumps(fn) -> int:
    before = database.write_generation()
    fn()
    return database.write_generation() - before


def test_every_kind_of_write_bumps_the_generation_once(mem_session):
    from sqlalchemy import delete, update
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    def add():
        with mem_session() as s:
            s.add(Setting(key="a", value="1"))
            s.commit()

    def change():
        with mem_session() as s:
            s.get(Setting, "a").value = "2"
            s.commit()

    def bulk_update():
        with mem_session() as s:
            s.execute(update(Setting).values(value="3"))
            s.commit()

    def legacy_update():
        with mem_session() as s:
            s.query(Setting).filter_by(key="a").update({"value": "4"})
            s.commit()

    def upsert():
        with mem_session() as s:
            s.execute(sqlite_insert(Setting).values(key="b", value="x").on_conflict_do_nothing())
            s.commit()

    def bulk_delete():
        with mem_session() as s:
            s.execute(delete(Setting).where(Setting.key == "b"))
            s.commit()

    def remove():
        with mem_session() as s:
            s.delete(s.get(Setting, "a"))
            s.commit()

    for write in (add, change, bulk_update, legacy_update, upsert, bulk_delete, remove):
        assert _bumps(write) == 1, write.__name__


def test_reads_never_bump_the_generation(mem_session):
    from sqlalchemy import select

    with mem_session() as s:
        s.add(Setting(key="a", value="1"))
        s.commit()

    def read_and_commit():
        with mem_session() as s:
            s.execute(select(Setting)).all()
            s.get(Setting, "a")
            s.query(Setting).count()
            s.commit()

    def read_and_close():
        s = mem_session()
        s.scalars(select(Setting)).all()
        s.close()

    assert _bumps(read_and_commit) == 0
    assert _bumps(read_and_close) == 0


def test_a_rolled_back_write_and_each_commit_bump_it(mem_session):
    def rolled_back():
        with mem_session() as s:
            s.add(Setting(key="c", value="1"))
            s.flush()
            s.rollback()

    def two_commits():
        with mem_session() as s:
            s.add(Setting(key="d", value="1"))
            s.commit()
            s.add(Setting(key="e", value="1"))
            s.commit()

    def savepoint():
        with mem_session() as s:
            with s.begin_nested():
                s.add(Setting(key="f", value="1"))
            s.commit()

    assert _bumps(rolled_back) == 1
    assert _bumps(two_commits) == 2
    assert _bumps(savepoint) == 1  # the savepoint is not the end of the transaction


def test_own_writes_count_this_threads_bumps_only(mem_session):
    import threading

    mine = database.own_writes()

    def write(key):
        with mem_session() as s:
            s.add(Setting(key=key, value="1"))
            s.commit()

    other = threading.Thread(target=write, args=("other",))
    other.start()
    other.join()
    write("mine")
    assert database.own_writes() - mine == 1


# ---------- C8: the Advisor page shares one build of the scored record ----------

import threading  # noqa: E402
from datetime import date as _date  # noqa: E402
from datetime import timedelta  # noqa: E402

import pandas as pd  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.models import AdviceCall, AdvisorReport, OpenOrder, PriceBar, Transaction, TxType  # noqa: E402
from app.routers import advisor as advisor_routes  # noqa: E402
from app.services import advice  # noqa: E402

ADVISOR_READS = ("/api/advisor/scorecard", "/api/advisor/today", "/api/advisor/recap", "/api/advisor/shadow")


def _add(*rows):
    with database.SessionLocal() as s:
        for r in rows:
            s.add(r)
        s.commit()
        return [r.id for r in rows if hasattr(r, "id")]


def _call_row(ticker, action, days_ago, **kw):
    now = datetime.now(timezone.utc)
    made = now - timedelta(days=days_ago)
    fields = dict(
        report_id=1, kind="moves", created_at=made, ticker=ticker, action=action,
        size_hint="$500", rationale="a reason", last_affirmed_at=made, times_affirmed=1,
        currency="USD", price_at_call=10.0,
    )
    fields.update(kw)
    return AdviceCall(**fields)


def _closes(days, series):
    idx = pd.date_range(end=pd.Timestamp(_date.today()), periods=days, freq="D")
    return pd.DataFrame(
        {t: [a + (b - a) * i / (days - 1) for i in range(days)] for t, (a, b) in series.items()},
        index=idx,
    )


@pytest.fixture
def record(stub_market):
    """A small scored record: buys and sells, one held, one followed, one
    with a resting order, one declined, one reversed; closes for each name
    and the benchmark. Made-up tickers and prices only."""
    _add(AdvisorReport(kind="moves", created_at=datetime.now(timezone.utc) - timedelta(days=30),
                       model="m", digest="d", content="## Bottom line\ncalls"))
    _add(
        Transaction(ticker="ZZB", type=TxType.BUY, date=_date(2025, 1, 2), quantity=20, price=10),
        Transaction(ticker="ZZC", type=TxType.BUY, date=_date(2025, 1, 2), quantity=5, price=40),
        Transaction(ticker="ZZE", type=TxType.BUY, date=_date.today() - timedelta(days=3),
                    quantity=4, price=21),
    )
    ids = _add(
        _call_row("ZZA", "buy", 20),
        _call_row("ZZB", "trim", 12, size_hint="trim to 3%"),
        _call_row("ZZC", "exit", 8, size_hint="full position"),
        _call_row("ZZD", "buy", 5, level=19.5),
        _call_row("ZZE", "buy", 6),
        _call_row("ZZF", "buy", 40, reversed_at=datetime.now(timezone.utc) - timedelta(days=30)),
        _call_row("ZZG", "buy", 2, declined_at=datetime.now(timezone.utc) - timedelta(days=1),
                  declined_reason="not now"),
    )
    _add(OpenOrder(ticker="ZZD", side="BUY", order_type="limit", quantity=10, limit_price=19.5,
                   currency="USD", placed_at=_date.today() - timedelta(days=2)))
    names = ("ZZA", "ZZB", "ZZC", "ZZD", "ZZE", "ZZF", "ZZG")
    stub_market["closes"] = _closes(60, {
        "ZZA": (8, 12), "ZZB": (10, 9), "ZZC": (40, 31), "ZZD": (22, 20),
        "ZZE": (20, 23), "ZZF": (5, 7), "ZZG": (30, 33), "SPY": (500, 520),
    })
    stub_market["quotes"] = {t: {"price": 11.0, "prev_close": 10.5} for t in names}
    return dict(zip(names, ids))


@pytest.fixture
def builds(monkeypatch):
    """Count the real scorecard builds behind the shared one."""
    real = advice.scorecard
    count = {"n": 0}

    def counted(db):
        count["n"] += 1
        return real(db)

    monkeypatch.setattr(advice, "scorecard", counted)
    return count


def _row(calls, call_id):
    return next((c for c in calls if c["id"] == call_id), None)


def test_each_advisor_response_is_byte_for_byte_what_it_was(record, builds, monkeypatch):
    """With the shared build off, each endpoint builds the record itself
    (the old code path, scorecard() unchanged); with it on, one build serves
    all four, and every byte is the same."""
    with monkeypatch.context() as m:
        m.setattr(advice, "shared_scorecard", lambda db: advice.scorecard(db))
        before = {path: client.get(path).content for path in ADVISOR_READS}
    assert builds["n"] == 4
    builds["n"] = 0
    after = {path: client.get(path).content for path in ADVISOR_READS}
    assert builds["n"] == 1
    for path in ADVISOR_READS:
        assert after[path] == before[path], path
    # The seed really scores: open, declined, reversed and order rows.
    statuses = {c["ticker"]: c["status"] for c in json.loads(after["/api/advisor/scorecard"])["calls"]}
    assert statuses["ZZG"] == "declined" and statuses["ZZF"] == "reversed"
    assert json.loads(after["/api/advisor/shadow"])["calls"] == 7


def test_four_parallel_reads_build_once(record, builds, monkeypatch):
    """The page's burst: four requests at once, each with its own session.
    The first builds; the others wait for it instead of building too."""
    counted = advice.scorecard  # the fixture's counting wrapper

    def slow(db):
        out = counted(db)
        threading.Event().wait(0.3)  # long enough for the others to arrive
        return out

    monkeypatch.setattr(advice, "scorecard", slow)
    calls = [
        lambda db: advisor_routes.get_scorecard(db=db),
        lambda db: advisor_routes.get_today(db=db),
        lambda db: advisor_routes.get_recap(db=db, week=None),
        lambda db: advisor_routes.get_shadow_book(db=db),
    ]
    barrier = threading.Barrier(len(calls))
    results, errors = [None] * len(calls), []

    def run(i):
        try:
            with database.SessionLocal() as db:
                barrier.wait(5)
                results[i] = calls[i](db)
        except Exception as exc:  # surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert errors == []
    assert builds["n"] == 1
    assert all(r is not None for r in results)
    assert results[0].overall.calls == 7


def test_an_untouched_record_is_shared_for_15_seconds_then_rebuilt(record, builds, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(advice, "_clock", lambda: clock["t"])
    client.get("/api/advisor/scorecard")
    assert builds["n"] == 1
    clock["t"] += 10
    client.get("/api/advisor/today")
    client.get("/api/advisor/scorecard")
    assert builds["n"] == 1  # within 15 s, nothing written: served from the shared build
    clock["t"] += 5.5
    client.get("/api/advisor/scorecard")
    assert builds["n"] == 2  # past 15 s from when it was built: rebuilt


def test_a_shared_build_holds_no_orm_rows_and_hands_out_copies(record):
    with database.SessionLocal() as db:
        rows, summaries, overall = advice.shared_scorecard(db)
        rows[0].status = "tampered"
        overall.calls = -1
        again, _, overall_again = advice.shared_scorecard(db)
    assert again[0].status != "tampered" and overall_again.calls == 7

    from sqlalchemy.orm import class_mapper
    from sqlalchemy.orm.exc import UnmappedClassError

    def mapped(value) -> bool:
        try:
            class_mapper(type(value))
            return True
        except UnmappedClassError:
            return False

    stored = advice._shared[2]
    for item in [*stored[0], *stored[1], stored[2]]:
        assert not mapped(item)
        for value in item.__dict__.values():
            assert not mapped(value)
            assert not isinstance(value, (list, dict, set)), "a mutable field needs a deep copy"


# The invariant: a write followed by a read never sees the old record.


def test_decline_and_reconsider_show_at_once(record, builds):
    call = record["ZZA"]
    today = client.get("/api/advisor/today").json()
    assert _row(today["calls"], call) is not None
    r = client.post(f"/api/advisor/scorecard/calls/{call}/decline", json={"reason": "not for me"})
    assert r.status_code == 200 and r.json()["status"] == "declined"
    assert _row(client.get("/api/advisor/today").json()["calls"], call) is None
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["status"] == "declined"
    r = client.delete(f"/api/advisor/scorecard/calls/{call}/decline")
    assert r.json()["status"] == "open"
    assert _row(client.get("/api/advisor/today").json()["calls"], call) is not None


def test_dispute_and_withdraw_show_at_once(record, builds):
    call = record["ZZA"]
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["disputed_at"] is None
    r = client.post(f"/api/advisor/scorecard/calls/{call}/dispute", json={"text": "the margin is shrinking"})
    assert r.status_code == 200 and r.json()["disputed_at"] is not None
    row = _row(client.get("/api/advisor/scorecard").json()["calls"], call)
    assert row["disputed_at"] is not None and row["dispute"] == "the margin is shrinking"
    client.delete(f"/api/advisor/scorecard/calls/{call}/dispute")
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["disputed_at"] is None


def test_a_new_transaction_changes_the_follow_state_at_once(record, builds):
    call = record["ZZA"]
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["followed"] == "no"
    _add(Transaction(ticker="ZZA", type=TxType.BUY, quantity=5, price=10,
                     date=_date.today() - timedelta(days=18)))
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["followed"] == "yes"


def test_an_order_placed_and_filled_shows_at_once(record, builds):
    call = record["ZZE"]
    with database.SessionLocal() as s:  # this call is about an order, not a trade
        s.query(Transaction).filter_by(ticker="ZZE").delete()
        s.commit()
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["followed"] == "no"
    r = client.post("/api/orders", json={"ticker": "ZZE", "side": "BUY", "quantity": 4, "limit_price": 20.5})
    assert r.status_code == 201
    order = r.json()["id"]
    placed = _row(client.get("/api/advisor/scorecard").json()["calls"], call)
    assert placed["followed"] == "order" and placed["order_id"] == order
    assert client.patch(f"/api/orders/{order}", json={"status": "filled"}).status_code == 200
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["followed"] == "yes"


def test_a_deleted_call_is_gone_at_once(record, builds):
    call = record["ZZB"]
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call) is not None
    assert client.delete(f"/api/advisor/scorecard/calls/{call}").status_code == 204
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call) is None
    assert _row(client.get("/api/advisor/today").json()["calls"], call) is None


def test_a_new_price_bar_that_flips_a_verdict_shows_at_once(record, builds, monkeypatch):
    """Verdicts are judged from the stored closes: here the closes come from
    the price store's table itself, and one new bar flips a buy from hit to
    miss."""
    def stored_closes(tickers, start):
        with database.SessionLocal() as s:
            rows = s.execute(
                select(PriceBar.ticker, PriceBar.date, PriceBar.close)
                .where(PriceBar.ticker.in_(tickers), PriceBar.date >= _date.fromisoformat(start))
            ).all()
        if not rows:
            return pd.DataFrame()
        frame = pd.DataFrame(rows, columns=["ticker", "date", "close"]).pivot(
            index="date", columns="ticker", values="close"
        )
        frame.index = pd.to_datetime(frame.index)
        return frame.sort_index()

    monkeypatch.setattr(advice.market_data, "get_close_series", stored_closes)
    call = record["ZZA"]  # a buy made 20 days ago
    _add(*[PriceBar(ticker="ZZA", date=_date.today() - timedelta(days=d), close=10 + (25 - d) * 0.1)
           for d in range(25, 0, -1)])
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["hit"] is True
    _add(PriceBar(ticker="ZZA", date=_date.today(), close=5.0))
    assert _row(client.get("/api/advisor/scorecard").json()["calls"], call)["hit"] is False


def test_a_changed_setting_shows_at_once(record, builds):
    assert client.get("/api/advisor/scorecard").json()["overall"]["benchmark"] == "SPY"
    assert client.put("/api/settings", json={"benchmark": "ZZBM"}).status_code == 200
    assert client.get("/api/advisor/scorecard").json()["overall"]["benchmark"] == "ZZBM"


def test_the_day_rolling_over_shows_at_once(record, builds, monkeypatch):
    """The follow window of a 13-day-old buy closes overnight: the next day's
    first read counts it as ignored, though nothing was written."""
    _add(_call_row("ZZH", "buy", 13))
    first = client.get("/api/advisor/scorecard").json()["overall"]["ignored_calls"]
    real_today = _date.today()

    class Tomorrow(_date):
        @classmethod
        def today(cls):
            return real_today + timedelta(days=2)

    monkeypatch.setattr(advice, "date", Tomorrow)
    second = client.get("/api/advisor/scorecard").json()["overall"]["ignored_calls"]
    assert builds["n"] == 2
    assert second > first


# ---------- C8: the Discovery list without its research text ----------

from app.models import Candidate  # noqa: E402
from app.schemas import CandidateOut, DiscoveryResponse  # noqa: E402

LONG_RESEARCH = "## Chain\n" + "A made-up supply-chain case for a made-up ticker. " * 400


@pytest.fixture
def pool():
    def cand(ticker, rationale, status="new", **kw):
        return Candidate(
            ticker=ticker, name=f"{ticker} Holdings", source="gap", theme="grid storage",
            thesis="cheap, growing", evidence_url="https://news.example.com/x",
            evidence_title="A story", rationale=rationale, last_price=12.5, currency="USD",
            sector="Utilities", status=status, **kw,
        )

    return _add(
        cand("ZZP", LONG_RESEARCH),
        cand("ZZQ", None),  # an old, unresearched candidate
        cand("ZZR", ""),  # a failed research pass
        cand("ZZS", LONG_RESEARCH, status="dismissed", dismiss_reason="not_now",
             resolved_at=datetime.now(timezone.utc)),
    )


def test_the_discovery_list_leaves_the_research_text_out(pool):
    body = client.get("/api/discovery").json()
    assert [c["ticker"] for c in body["candidates"]] == ["ZZS", "ZZR", "ZZQ", "ZZP"]
    for c in body["candidates"]:
        assert "rationale" not in c
    assert {c["ticker"]: c["has_rationale"] for c in body["candidates"]} == {
        "ZZP": True, "ZZQ": False, "ZZR": False, "ZZS": True,
    }
    # Every other field as before, in the same order, has_rationale in the
    # place rationale had.
    keys = list(body["candidates"][0])
    full_keys = list(CandidateOut.model_fields)
    assert keys == [("has_rationale" if k == "rationale" else k) for k in full_keys]
    assert set(body) == {"candidates", "web_enabled", "llm_enabled", "llm_ready"}


def test_full_true_answers_exactly_the_old_payload(pool):
    r = client.get("/api/discovery?full=true")
    with database.SessionLocal() as db:
        from app.services import discovery, llm_providers

        llm_enabled, llm_ready = llm_providers.llm_status(db)
        old = DiscoveryResponse(
            candidates=[CandidateOut.model_validate(c) for c in discovery.list_candidates(db)],
            web_enabled=llm_providers.web_enabled(db),
            llm_enabled=llm_enabled,
            llm_ready=llm_ready,
        )
    assert r.content == old.model_dump_json().encode()
    assert r.json()["candidates"][3]["rationale"] == LONG_RESEARCH


def test_the_summary_is_much_smaller(pool):
    small = len(client.get("/api/discovery").content)
    full = len(client.get("/api/discovery?full=true").content)
    assert small * 10 < full


def test_one_candidate_in_full_and_a_404(pool):
    zzp = pool[0]
    r = client.get(f"/api/discovery/{zzp}")
    assert r.status_code == 200
    assert r.json() == json.loads(client.get("/api/discovery?full=true").content)["candidates"][3]
    assert r.json()["rationale"] == LONG_RESEARCH
    assert client.get("/api/discovery/987654").status_code == 404
    # The quotes route is not taken for a candidate id.
    assert client.get("/api/discovery/quotes").status_code == 200
