"""State-changing requests driven by a foreign web page are refused.

CORS only withholds the response; without this check a hostile page open
on a tailnet device could start LLM runs or promote candidates with a
body-less POST it never needs to read the answer of.
"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
TARGET = "/api/orchestrator/stop"  # body-less POST, idempotent when idle


def test_browser_cross_site_post_is_refused():
    r = client.post(TARGET, headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post(TARGET, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_a_write_from_another_app_on_the_same_site_is_refused():
    # Another port of this machine, or another machine of the tailnet.
    r = client.post(TARGET, headers={"Sec-Fetch-Site": "same-site", "Origin": "https://pi.example:9443"})
    assert r.status_code == 403
    r = client.post(TARGET, headers={"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:5173"})
    assert r.status_code != 403  # the Vite dev server calling the backend


def test_same_origin_and_dev_origin_posts_pass():
    r = client.post(TARGET, headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"})
    assert r.status_code != 403
    r = client.post(TARGET, headers={"Origin": "http://localhost:5173"})
    assert r.status_code != 403


def test_same_origin_verdict_wins_over_a_proxy_rewritten_host():
    # Behind tailscale serve the Host the app sees may not be the public
    # name; the browser's own Sec-Fetch-Site verdict settles it.
    r = client.post(TARGET, headers={"Sec-Fetch-Site": "same-origin", "Origin": "https://pi.example"})
    assert r.status_code != 403
    # Legacy browser without Sec-Fetch-Site: the forwarded host still matches.
    r = client.post(TARGET, headers={"Origin": "https://pi.example", "X-Forwarded-Host": "pi.example"})
    assert r.status_code != 403


def test_headerless_clients_such_as_curl_pass():
    assert client.post(TARGET).status_code != 403


def test_reads_are_never_refused():
    r = client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert r.status_code == 200
