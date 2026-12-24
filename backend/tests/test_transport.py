"""Wire-level behaviour of the app: response compression and cache policy.

The SPA's biggest downloads (the 605 KB echarts chunk, ~300 KB holdings and
history JSON) used to cross the tailnet uncompressed; phones on a mobile
link felt it most. GZip is opt-in per request (Accept-Encoding) and only
kicks in above a size floor, so tiny polls stay cheap.

Nothing set Cache-Control before, so browsers cached the shell heuristically
off Last-Modified and a phone kept the pre-deploy bundle for hours. Now:
fingerprinted /assets are immutable for a year, the shell and other static
files always revalidate, API data is never stored.
"""
import gzip
import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import IMMUTABLE, STATIC_DIR, app

client = TestClient(app)
BIG_JSON = "/openapi.json"  # >100 KB, no DB or market data behind it

needs_built_spa = pytest.mark.skipif(
    not STATIC_DIR.exists(), reason="SPA route only mounts when static/ is built"
)


# ---------- compression ----------


def test_large_json_is_gzipped_when_the_client_accepts_it():
    with client.stream("GET", BIG_JSON, headers={"Accept-Encoding": "gzip"}) as r:
        raw = b"".join(r.iter_raw())  # the bytes on the wire, not httpx-decoded
        assert r.status_code == 200
        assert r.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in r.headers.get("vary", "").lower()

    plain = client.get(BIG_JSON, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert json.loads(gzip.decompress(raw)) == plain.json()
    assert len(raw) < len(plain.content) / 3  # JSON compresses well


def test_small_replies_stay_uncompressed():
    # Below the 1 KB floor the gzip framing would cost more than it saves.
    r = client.get("/api/health", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert r.json() == {"status": "ok"}


# ---------- cache policy ----------


@pytest.fixture
def static_root(tmp_path, monkeypatch):
    """A throwaway static dir the SPA catch-all serves from (it reads
    main.STATIC_DIR per request; the /assets mount stays the real one)."""
    root = tmp_path / "static"
    root.mkdir()
    (root / "index.html").write_text("<!doctype html><title>app</title>")
    (root / "manifest.webmanifest").write_text('{"name": "app"}')
    monkeypatch.setattr(main, "STATIC_DIR", root)
    return root


def test_api_replies_are_never_stored():
    assert client.get("/api/health").headers["cache-control"] == "no-store"
    assert client.get("/api/status").headers["cache-control"] == "no-store"


@needs_built_spa
def test_fingerprinted_assets_are_immutable_and_revalidate_to_304():
    asset = next(iter((STATIC_DIR / "assets").glob("*.js")), None)
    if asset is None:
        pytest.skip("no built asset to serve")
    path = f"/assets/{asset.name}"

    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["cache-control"] == IMMUTABLE

    # A conditional GET on the same fingerprint stays immutable on the 304.
    r = client.get(path, headers={"If-None-Match": r.headers["etag"]})
    assert r.status_code == 304
    assert r.headers["cache-control"] == IMMUTABLE


@needs_built_spa
def test_missing_asset_is_not_pinned_for_a_year():
    # A stale tab asking for a pre-deploy hash gets a 404 that revalidates,
    # never one the browser keeps for a year.
    r = client.get("/assets/Dashboard-0LDHA5H.js")
    assert r.status_code == 404
    assert r.headers["cache-control"] == "no-cache"


@needs_built_spa
def test_shell_and_plain_static_files_always_revalidate(static_root):
    index_html = (static_root / "index.html").read_text()
    for path in ("/", "/portfolio", "/goal/anything"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.text == index_html
        assert r.headers["cache-control"] == "no-cache"

    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.json() == {"name": "app"}
    assert r.headers["cache-control"] == "no-cache"
