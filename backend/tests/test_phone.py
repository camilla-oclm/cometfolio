"""`cometfolio phone`: the app behind `tailscale serve`, open to one account.

The names and accounts are invented; nothing here talks to Tailscale.
"""
import importlib.util
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
NAME = "my-laptop.example.ts.net"
OWNER = "me@example.com"


def _load():
    path = Path(__file__).resolve().parents[2] / "packaging" / "phone.py"
    spec = importlib.util.spec_from_file_location("phone", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


phone = _load()


# ---------- who is let in ----------


@pytest.fixture
def phone_on(monkeypatch):
    monkeypatch.delenv("PORTFOLIO_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("PORTFOLIO_PHONE_HOST", NAME)
    monkeypatch.setenv("PORTFOLIO_PHONE_USER", OWNER)


def _ask(login=None, host=f"{NAME}:8642", path="/api/health", **extra):
    """A request as `tailscale serve` passes it on."""
    headers = {"Host": host, "X-Forwarded-Host": host, "X-Forwarded-For": "100.64.0.9", "X-Forwarded-Proto": "https"}
    if login:
        headers["Tailscale-User-Login"] = login
    return client.get(path, headers=headers | extra)


def test_the_owner_is_let_in(phone_on):
    assert _ask(OWNER).status_code == 200
    assert _ask("Me@Example.com").status_code == 200


@pytest.mark.parametrize("login", [None, "someone@example.com", "me@example.com.evil.example", " "])
def test_nobody_else_is(phone_on, login):
    for path in ("/api/health", "/api/settings", "/", "/docs"):
        r = _ask(login, path=path)
        assert r.status_code == 403
        assert r.json() == {"detail": "Only the Tailscale account that owns this app can open it."}


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1:8642", "[::1]"])
def test_a_device_that_calls_itself_localhost_is_not_let_in(phone_on, host):
    # Serve passes on the Host the device sent, so the Host proves nothing.
    assert _ask("someone@example.com", host=host).status_code == 403
    assert _ask(None, host=host).status_code == 403


@pytest.mark.parametrize("header", ["X-Forwarded-Host", "X-Forwarded-For", "X-Forwarded-Proto", "Forwarded"])
def test_any_mark_of_a_proxy_is_enough_to_ask_who_it_is(phone_on, header):
    assert client.get("/api/health", headers={"Host": "localhost", header: "x"}).status_code == 403


def test_a_write_from_another_account_is_refused(phone_on):
    headers = {"Host": NAME, "X-Forwarded-Host": NAME, "Tailscale-User-Login": "someone@example.com"}
    assert client.post("/api/orchestrator/stop", headers=headers).status_code == 403


def test_this_computer_needs_no_account(phone_on):
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8642"}).status_code == 200


def test_the_name_is_added_to_the_hosts_and_other_names_stay_out(phone_on, monkeypatch):
    assert _ask(OWNER, host="evil.example").status_code == 400
    monkeypatch.setenv("PORTFOLIO_ALLOWED_HOSTS", "box.example")
    assert _ask(OWNER).status_code == 200
    assert _ask(OWNER, host="box.example").status_code == 200
    monkeypatch.setenv("PORTFOLIO_ALLOWED_HOSTS", "")  # every host, asked for
    assert _ask(OWNER, host="other.example").status_code == 200


def test_without_the_command_nothing_changes(monkeypatch):
    monkeypatch.delenv("PORTFOLIO_PHONE_HOST", raising=False)
    monkeypatch.delenv("PORTFOLIO_PHONE_USER", raising=False)
    monkeypatch.setenv("PORTFOLIO_ALLOWED_HOSTS", f"{NAME},127.0.0.1")
    assert _ask(None).status_code == 200  # a server set up by hand (deploy/README.md)
    monkeypatch.delenv("PORTFOLIO_ALLOWED_HOSTS")
    assert _ask(OWNER).status_code == 400


# ---------- what Tailscale says about this computer ----------


def _status(**changes):
    me = {"DNSName": f"{NAME}.", "UserID": 7, "TailscaleIPs": ["100.64.0.1", "fd7a:115c:a1e0::1"]}
    return {
        "BackendState": "Running",
        "Self": me | changes.pop("Self", {}),
        "CurrentTailnet": {"MagicDNSEnabled": True},
        "CertDomains": [NAME],
        "User": {"7": {"LoginName": OWNER}, "8": {"LoginName": "someone@example.com"}},
    } | changes


def test_the_name_the_account_and_the_address():
    assert phone.facts(_status()) == (NAME, OWNER, "100.64.0.1")


@pytest.mark.parametrize(
    ("status", "says"),
    [
        ({}, "sudo tailscale up"),
        (_status(BackendState="NeedsLogin"), "sudo tailscale up"),
        (_status(Self={"Tags": ["tag:server"]}), "has a tag"),
        (_status(CurrentTailnet={"MagicDNSEnabled": False}), "MagicDNS"),
        (_status(CertDomains=None), "HTTPS"),
        (_status(User={}), "which account"),
        (_status(User={"7": {"LoginName": 'x" y'}}), "which account"),
        (_status(Self={"TailscaleIPs": None}), "which account"),
    ],
)
def test_what_is_missing_is_said_in_words(status, says):
    with pytest.raises(phone.NotReady, match=says):
        phone.facts(status)


def _site(port, proxy, name=NAME, path="/"):
    return {
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {f"{name}:{port}": {"Handlers": {path: {"Proxy": proxy}}}},
    }


@pytest.mark.parametrize(
    ("config", "answer"),
    [
        ({}, "off"),
        ({"TCP": None, "Web": None}, "off"),
        (_site(443, "http://127.0.0.1:8642"), "off"),
        (_site(8642, "http://127.0.0.1:8642"), "on"),
        (_site(8642, "http://127.0.0.1:8642", name="old-name.example.ts.net"), "on"),
        (_site(8642, "http://127.0.0.1:3000"), "other"),
        (_site(8642, "http://127.0.0.1:8642", path="/app"), "other"),
        ({"TCP": {"8642": {"TCPForward": "127.0.0.1:22"}}}, "other"),
        ({"Foreground": {"a1": _site(8642, "http://127.0.0.1:3000")}}, "other"),
    ],
)
def test_what_the_port_is_used_for(config, answer):
    assert phone.served(json.loads(json.dumps(config)), "8642") == answer


def test_the_code_is_square_and_black_on_white():
    lines = phone.qr(f"https://{NAME}:8642").split("\n")
    assert all(line.startswith("  \033[38;5;16;48;5;231m") and line.endswith("\033[0m") for line in lines)
    plain = [re.sub(r"\033\[[0-9;]*m", "", line)[2:] for line in lines]
    assert {len(line) for line in plain} == {33}
    assert len(plain) == 17  # 33 rows, two to a line
    assert plain[0].strip() == ""  # the white edge a camera needs
