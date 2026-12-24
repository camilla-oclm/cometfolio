"""SPA static serving must never escape the static root.

Regression guard for the encoded-traversal hole where ``/..%2fdata%2fportfolio.db``
(and friends) served the financial DB, its stored API key/webhook, or any other
process-readable file straight out of the catch-all SPA route.
"""
import warnings

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import STATIC_DIR, _safe_static_file, app


@pytest.fixture
def static_root(tmp_path, monkeypatch):
    """A throwaway static dir with a real asset and a secret sibling outside it."""
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>app</title>")
    (root / "assets" / "app.js").write_text("console.log(1)")
    # Mirrors prod: the DB/secrets live *next to* static/, one hop out.
    (tmp_path / "secret.db").write_text("TOP SECRET")
    monkeypatch.setattr(main, "STATIC_DIR", root)
    return root


def test_serves_real_files_inside_root(static_root):
    assert _safe_static_file("index.html") == static_root / "index.html"
    assert _safe_static_file("assets/app.js") == static_root / "assets" / "app.js"


def test_empty_and_missing_paths_fall_back(static_root):
    assert _safe_static_file("") is None           # -> index.html
    assert _safe_static_file("nope.js") is None     # -> index.html


@pytest.mark.parametrize(
    "attack",
    [
        "../secret.db",
        "../../etc/passwd",
        "assets/../../secret.db",
        "../app/main.py",
    ],
)
def test_traversal_escapes_are_rejected(static_root, attack):
    # None means the route serves index.html, never the escaped file.
    assert _safe_static_file(attack) is None


@pytest.mark.skipif(
    not STATIC_DIR.exists(), reason="SPA route only mounts when static/ is built"
)
def test_encoded_traversal_over_the_wire_is_contained():
    """The exact pre-fix attack now yields index.html, not real source/data."""
    warnings.filterwarnings("ignore")
    client = TestClient(app)
    index_html = (STATIC_DIR / "index.html").read_text()

    r = client.get("/..%2fapp%2fmain.py")
    assert r.status_code == 200
    assert r.text == index_html  # fell back to the SPA shell; no source leaked

    # A legitimate SPA path still resolves to the shell.
    assert client.get("/portfolio").text == index_html
