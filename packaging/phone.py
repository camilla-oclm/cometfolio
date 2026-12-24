#!/usr/bin/env python3
"""The parts of `cometfolio phone` that are easier in Python than in a shell.

phone.py facts        reads `tailscale status --json`; prints this computer's name
                      in the network, the owner's account and its address there
phone.py served PORT  reads `tailscale serve status --json`; prints "on" when it
                      passes PORT on to the app, "other" when PORT is used for
                      something else, "off" when it is not used
phone.py qr URL       prints the address as a code for the phone's camera
"""
import json
import re
import sys

DNS_PAGE = "https://login.tailscale.com/admin/dns"


class NotReady(Exception):
    """Something the owner has to do in Tailscale first."""


def facts(status: dict) -> tuple[str, str, str]:
    if status.get("BackendState") != "Running":
        raise NotReady("Tailscale is not connected on this computer. Run: sudo tailscale up")
    me = status.get("Self") or {}
    if me.get("Tags"):
        raise NotReady(
            "this computer has a tag in Tailscale, so it belongs to no account, and the app could not tell "
            "you from anybody else. Remove the tag, or sign this computer in with your own account."
        )
    name = (me.get("DNSName") or "").rstrip(".").lower()
    if not name or not (status.get("CurrentTailnet") or {}).get("MagicDNSEnabled"):
        raise NotReady(f"names are off in your Tailscale network. Switch MagicDNS on at {DNS_PAGE}")
    if name not in (status.get("CertDomains") or []):
        raise NotReady(f"certificates are off in your Tailscale network. Switch HTTPS on at {DNS_PAGE}")
    user = (status.get("User") or {}).get(str(me.get("UserID"))) or {}
    login = user.get("LoginName") or ""
    addresses = me.get("TailscaleIPs") or []
    # Name and login end up in a settings file with quoting rules of its own.
    if not re.fullmatch(r"[a-z0-9.-]+", name) or not re.fullmatch(r"[^\s\"'\\$`]+", login) or not addresses:
        raise NotReady("Tailscale does not say which account this computer belongs to.")
    return name, login, addresses[0]


def served(config: dict, port: str) -> str:
    # A `tailscale serve` left running in a terminal is listed apart.
    parts = [config, *(config.get("Foreground") or {}).values()]
    used = False
    for part in parts:
        used = used or port in (part.get("TCP") or {})
        for address, site in (part.get("Web") or {}).items():
            if address.rpartition(":")[2] != port:
                continue
            used = True
            root = (site.get("Handlers") or {}).get("/") or {}
            if root.get("Proxy") == f"http://127.0.0.1:{port}":
                return "on"
    return "other" if used else "off"


def qr(url: str) -> str:
    """Two rows of the code per line of text, in black on white whatever the
    terminal's own colours are: not every camera reads it the other way round."""
    import segno

    rows = [list(row) for row in segno.make(url, error="m", micro=False).matrix_iter(border=2)]
    if len(rows) % 2:
        rows.append([0] * len(rows[0]))
    blocks = {(0, 0): " ", (1, 0): "▀", (0, 1): "▄", (1, 1): "█"}
    return "\n".join(
        "  \033[38;5;16;48;5;231m" + "".join(blocks[bool(a), bool(b)] for a, b in zip(top, bottom)) + "\033[0m"
        for top, bottom in zip(rows[::2], rows[1::2])
    )


def main(args: list[str]) -> int:
    try:
        match args:
            case ["facts"]:
                print("\n".join(facts(json.load(sys.stdin))))
            case ["served", port]:
                print(served(json.load(sys.stdin) or {}, port))
            case ["qr", url]:
                print(qr(url))
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except NotReady as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
