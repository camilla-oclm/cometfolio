"""/api/status must expose the LLM-gate holder.

A long ask (or pipeline) keeps running server-side after the user navigates
away, holding the app-wide gate; the Ask panel reads ``llm_busy`` to explain
why submitting is locked and to unlock the moment the holder finishes —
instead of greeting a follow-up question with a bare 409.
"""
from fastapi.testclient import TestClient

from app.main import app
from app.services import llm_gate


def test_status_reports_llm_gate_holder():
    client = TestClient(app)
    assert client.get("/api/status").json()["llm_busy"] is None
    with llm_gate.busy("an advisor answer"):
        assert client.get("/api/status").json()["llm_busy"] == "an advisor answer"
    assert client.get("/api/status").json()["llm_busy"] is None


def test_status_version_reads_first_line_of_version_file(tmp_path, monkeypatch):
    f = tmp_path / "VERSION"
    f.write_text("abc1234 2026-11-14T10:00:00+00:00\nignored\n")
    monkeypatch.setattr("app.main.VERSION_FILE", f)
    client = TestClient(app)
    assert client.get("/api/status").json()["version"] == "abc1234 2026-11-14T10:00:00+00:00"


def test_status_version_is_dev_when_file_missing_or_empty(tmp_path, monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr("app.main.VERSION_FILE", tmp_path / "nope")
    assert client.get("/api/status").json()["version"] == "dev"
    empty = tmp_path / "VERSION"
    empty.write_text("")
    monkeypatch.setattr("app.main.VERSION_FILE", empty)
    assert client.get("/api/status").json()["version"] == "dev"
