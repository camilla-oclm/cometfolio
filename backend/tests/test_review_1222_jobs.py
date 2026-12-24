"""The jobs-and-scripts findings of the 2026-12-22 review. Generic data only;
the scripts run on throwaway copies with ssh, rsync and friends stubbed."""
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import textwrap
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import Alert, AlertRule, Candidate, NewsArticle
from app.routers.settings import _set_setting, get_setting
from app.services import (
    alphavantage,
    claude_cli,
    discovery,
    earnings,
    llm_providers,
    maintenance,
    market_data,
    notify,
    transcripts,
)

ROOT = Path(__file__).resolve().parents[2]


# ---------- E2: a transcript summary that keeps failing ----------


@pytest.fixture
def one_transcript(monkeypatch):
    monkeypatch.setattr(transcripts, "_summary_failures", {}, raising=False)
    monkeypatch.setattr(llm_providers, "require_llm", lambda db: None)
    with SessionLocal() as db:
        db.add(NewsArticle(ticker="AAA", url="av-transcript://AAA/2026Q3",
                           title="t", source="x", content="c"))
        db.commit()


def _ticks(monkeypatch, answer, n=96):
    calls = []

    def chat(*a, **k):
        calls.append(1)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm_providers, "chat", chat)
    for _ in range(n):
        maintenance.summarize_transcripts()
    return len(calls)


@pytest.mark.parametrize("answer", ["", llm_providers.TransportError("took too long")])
def test_a_failing_summary_is_given_up_on(one_transcript, monkeypatch, answer):
    assert _ticks(monkeypatch, answer) == transcripts.MAX_SUMMARY_FAILURES


@pytest.mark.parametrize("answer", [
    llm_providers.RateLimitError("usage limit reached"),
    llm_providers.ProviderError("Claude Code isn't signed in on this machine"),
])
def test_a_limit_or_a_refusal_is_not_the_transcripts_failure(one_transcript, monkeypatch, answer):
    assert _ticks(monkeypatch, answer, n=10) == 10
    assert _ticks(monkeypatch, "- fine", n=2) == 1


# ---------- G14: a burst of alerts ----------


def _burst(monkeypatch, fail_from=None, n=25):
    sent = []

    def post(url, json, timeout):
        if fail_from is not None and len(sent) >= fail_from:
            raise RuntimeError("down")
        sent.append(json["content"])
        return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(notify, "_webhook", lambda db: "https://discord.com/api/webhooks/x")
    monkeypatch.setattr(notify.httpx, "post", post)
    monkeypatch.setattr(market_data, "get_info", lambda t: {"currency": "USD"})
    with SessionLocal() as db:
        rows = [
            Alert(ticker=f"T{i:02d}", rule=AlertRule.PRICE_BELOW, threshold=100.0,
                  notes="advisor buy call 2-3% · act by 2026-12-30 " * 2,
                  triggered_at=datetime.now(timezone.utc), triggered_price=99.0)
            for i in range(n)
        ]
        db.add_all(rows)
        db.commit()
        notify.push_alerts(db, rows)
    with SessionLocal() as db:
        pushed = {a.ticker for a in db.scalars(select(Alert)) if a.pushed_at}
    named = {f"T{i:02d}" for i in range(n) if any(f"**T{i:02d}**" in m for m in sent)}
    return sent, named, pushed


def test_a_burst_goes_out_in_as_many_messages_as_needed(monkeypatch):
    sent, named, pushed = _burst(monkeypatch)
    assert len(sent) > 1 and all(len(m) <= notify.MAX_CONTENT for m in sent)
    assert len(named) == 25 and pushed == named


def test_only_the_alerts_of_a_sent_message_are_marked_pushed(monkeypatch):
    sent, named, pushed = _burst(monkeypatch, fail_from=1)
    assert len(sent) == 1
    assert pushed == named and 0 < len(pushed) < 25
    assert not notify._in_flight


def test_one_alert_longer_than_a_message_is_still_sent(monkeypatch):
    monkeypatch.setattr(notify, "MAX_CONTENT", 80)
    sent, named, pushed = _burst(monkeypatch, n=2)
    assert all(len(m) <= 80 for m in sent) and pushed == named == {"T00", "T01"}


# ---------- G15: the backup does not depend on the other daily jobs ----------


def _one_round(monkeypatch):
    import asyncio

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(maintenance.run_forever())


def test_a_failing_daily_job_does_not_skip_the_backup(monkeypatch, tmp_path):
    def boom():
        raise KeyError("AAA")

    for name in ("refresh_market_data", "check_alerts", "sync_actions", "summarize_transcripts"):
        monkeypatch.setattr(maintenance, name, lambda: None)
    monkeypatch.setattr(maintenance, "daily_tasks", boom)
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    made = []
    monkeypatch.setattr(maintenance, "backup_db", lambda f: (made.append(f.name), f.parent.mkdir(exist_ok=True), f.touch()))
    _one_round(monkeypatch)
    _one_round(monkeypatch)  # the same day: once
    assert made == [f"portfolio-{date.today().isoformat()}.db"]


# ---------- G16 / G17: discovery ----------


def test_nordic_share_classes_are_kept():
    symbols = ["HEIA.AS", "NOVO-B.CO", "VOLV-B.ST", "BRK-B", "BRK.B", "BTC-USD"]
    raw = json.dumps({"candidates": [{"ticker": t, "result": 1} for t in symbols]})
    assert [c["ticker"] for c in discovery._parse_candidates(raw)] == symbols
    junk = json.dumps({"candidates": [{"ticker": t} for t in ("A B", "X-Y-Z.CO", "TOOLONGNAME")]})
    assert discovery._parse_candidates(junk) == []


@pytest.mark.parametrize("unanswered", [{}, {"trailingPegRatio": None}])
def test_a_failed_sector_lookup_is_asked_again(monkeypatch, unanswered):
    info = {"v": unanswered}
    monkeypatch.setattr(market_data, "get_info", lambda t: info["v"])
    with SessionLocal() as db:
        db.add_all([Candidate(ticker=t, source="gap", status="new")
                    for t in ("AAA", "NOVO-B.CO", "BBB-B", "BTC-USD")])
        db.commit()
        discovery.ensure_sectors(db)
        got = {c.ticker: c.sector for c in db.scalars(select(Candidate))}
        assert got == {"AAA": "", "NOVO-B.CO": "", "BBB-B": "", "BTC-USD": "Crypto"}
        info["v"] = {"quoteType": "EQUITY", "sector": "Technology"}
        discovery.ensure_sectors(db)
        got = {c.ticker: c.sector for c in db.scalars(select(Candidate))}
        assert got["AAA"] == got["NOVO-B.CO"] == got["BBB-B"] == "Technology"


# ---------- G18 / G20: Alpha Vantage ----------


@pytest.fixture
def av(monkeypatch):
    state = {"calls": 0, "body": None}

    def get(url, params, timeout):
        state["calls"] += 1
        if state["body"] is None:
            raise OSError("down")
        return SimpleNamespace(text=state["body"], raise_for_status=lambda: None)

    monkeypatch.setattr(alphavantage.httpx, "get", get)
    monkeypatch.setattr(alphavantage, "MIN_CALL_INTERVAL_SECONDS", 0)
    with SessionLocal() as db:
        _set_setting(db, "alphavantage_api_key", "SECRETKEY123")
        db.commit()
    return state


@pytest.mark.parametrize("body", [None, json.dumps({"Information": "Invalid call."}), "nonsense"])
def test_a_failed_calendar_call_waits_a_few_hours(av, body):
    av["body"] = body
    with SessionLocal() as db:
        for _ in range(26):  # 6.5 hours of ticks
            earnings.ensure_fresh(db)
        assert av["calls"] == 1
        past = datetime.now(timezone.utc) - timedelta(seconds=earnings.RETRY_AFTER_SECONDS + 60)
        _set_setting(db, earnings.FAILED_KEY, past.replace(tzinfo=None).isoformat())
        db.commit()
        earnings.ensure_fresh(db)
        assert av["calls"] == 2


def test_a_good_calendar_call_clears_the_wait(av):
    av["body"] = "symbol,reportDate,fiscalDateEnding\n"
    with SessionLocal() as db:
        _set_setting(db, earnings.FAILED_KEY, "2000-01-01T00:00:00")
        db.commit()
        earnings.ensure_fresh(db)
        assert earnings.cache(db)["events"] == {}
        assert get_setting(db, earnings.FAILED_KEY) == ""


def test_the_key_is_never_logged(av, caplog):
    av["body"] = json.dumps({"Information": "We have detected your API key as SECRETKEY123 "
                                            "and the limit is 25 requests per day."})
    with caplog.at_level(logging.DEBUG, logger="app"), SessionLocal() as db:
        assert alphavantage.get(db, {"function": "X"}, purpose="probe") is None
        assert alphavantage.budget_state(db)["exhausted"]
    assert "answered a notice" in caplog.text and "SECRETKEY123" not in caplog.text


# ---------- G19: plan-limit wordings ----------


@pytest.mark.parametrize("text", [
    "You've hit your weekly limit · resets 3pm",
    "You've hit your session limit",
    "You've reached your Opus weekly limit",
    "You have reached your 5-hour limit.",
    "You've used all of your organization's monthly spend limit",
])
def test_your_limit_wordings_are_a_rate_limit(text):
    error = claude_cli._error_for({"result": text, "is_error": True})
    assert isinstance(error, claude_cli.RateLimitError)


@pytest.mark.parametrize("text", [
    "Prompt is too long: it exceeds your context limit",
    "Input is over your file size limit",
    "Something else failed",
])
def test_other_limits_are_not_a_plan_limit(text):
    error = claude_cli._error_for({"result": text, "is_error": True})
    assert not isinstance(error, claude_cli.RateLimitError)


# ---------- G22: amounts ----------

_JSON = {"content-type": "application/json"}


@pytest.mark.parametrize("path,body", [
    ("", '{"date":"2026-01-05","amount":%s}'),
    ("/exchange", '{"date":"2026-01-05","from_currency":"USD","from_amount":%s,"to_currency":"EUR","to_amount":1}'),
    ("/exchange", '{"date":"2026-01-05","from_currency":"USD","from_amount":1,"to_currency":"EUR","to_amount":%s}'),
])
@pytest.mark.parametrize("amount", ["1e999", "-1e999", "NaN", "Infinity", '"inf"'])
def test_an_endless_or_missing_number_is_no_amount(path, body, amount):
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post("/api/cashflows" + path, content=body % amount, headers=_JSON)
    assert r.status_code == 422, r.text
    assert client.get("/api/cashflows").json() == []


def test_the_other_side_of_an_exchange_takes_no_endless_number():
    client = TestClient(app, raise_server_exceptions=False)
    rows = client.post("/api/cashflows/exchange", json={
        "date": "2026-01-05", "from_currency": "USD", "from_amount": 10,
        "to_currency": "EUR", "to_amount": 9}).json()
    r = client.put(f"/api/cashflows/{rows[0]['id']}", headers=_JSON,
                   content='{"date":"2026-01-05","amount":-10,"currency":"USD","partner_amount":1e999}')
    assert r.status_code == 422


@pytest.mark.parametrize("raw", ["inf", "nan", "1e999"])
def test_the_conduct_minimum_must_be_a_number(raw):
    client = TestClient(app)
    client.put("/api/settings", json={"conduct_min_trade_amount": "50"})
    r = client.put("/api/settings", json={"conduct_min_trade_amount": raw})
    assert r.status_code == 422
    assert client.get("/api/settings").json()["conduct_min_trade_amount"] == "50"


@pytest.mark.parametrize("raw,stored", [
    ("1234567.89", "1234567.89"), ("1,000,000", "1000000"), ("250.0", "250"), ("0", ""),
])
def test_the_conduct_minimum_is_stored_in_full(raw, stored):
    r = TestClient(app).put("/api/settings", json={"conduct_min_trade_amount": raw})
    assert r.json()["conduct_min_trade_amount"] == stored


# ---------- the scripts: a throwaway checkout with stub commands ----------


def _stub(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body))
    path.chmod(0o755)


def _env(bin_dir: Path, **extra) -> dict:
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **extra}


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "deploy", repo / "deploy", ignore=shutil.ignore_patterns("__pycache__"))
    (repo / "backend" / "data").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    return repo, bin_dir


# ---------- E3: pull-db-from-pi.sh ----------


def _rows(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT v FROM t ORDER BY v")]
    finally:
        conn.close()


def _wal_left_behind(db: Path, value: str) -> None:
    """A database whose last writer was killed: the row is only in the -wal."""
    code = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('CREATE TABLE t (v TEXT)'); c.commit()\n"
        "c.execute('INSERT INTO t VALUES (?)', (sys.argv[2],)); c.commit(); os._exit(0)\n"
    )
    subprocess.run(["python3", "-I", "-c", code, str(db), value], check=True)
    assert Path(f"{db}-wal").stat().st_size > 0


def _pull(checkout, tmp_path, rsync: str = 'cp "$PULLED" "${@: -1}"'):
    repo, bin_dir = checkout
    pulled = tmp_path / "from-pi.db"
    if not pulled.exists():
        conn = sqlite3.connect(pulled)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('new')")
        conn.commit()
        conn.close()
    _stub(bin_dir, "ssh", """
        cat >/dev/null
        case "$*" in *mktemp*) echo /nowhere/portfolio-pull.x ;; esac
    """)
    _stub(bin_dir, "rsync", rsync)
    return subprocess.run(
        ["bash", str(repo / "deploy" / "pull-db-from-pi.sh")], capture_output=True, text=True,
        env=_env(bin_dir, PULLED=str(pulled)), stdin=subprocess.DEVNULL, timeout=60,
    )


def test_a_pull_replaces_what_the_wal_held_and_keeps_it_in_the_safety_copy(checkout, tmp_path):
    data = checkout[0] / "backend" / "data"
    _wal_left_behind(data / "portfolio.db", "old")

    done = _pull(checkout, tmp_path)

    assert done.returncode == 0, done.stderr
    assert _rows(data / "portfolio.db") == ["new"]
    (safety,) = data.glob("dev-before-pull-*.db")
    assert _rows(safety) == ["old"]
    assert not list(data.glob("*incoming*"))


@pytest.mark.parametrize("rsync", ["exit 12", 'echo half > "${@: -1}"; exit 12',
                                   'echo garbage > "${@: -1}"'])
def test_a_failed_pull_leaves_the_old_database(checkout, tmp_path, rsync):
    data = checkout[0] / "backend" / "data"
    _wal_left_behind(data / "portfolio.db", "old")

    done = _pull(checkout, tmp_path, rsync)

    assert done.returncode != 0
    assert _rows(data / "portfolio.db") == ["old"]
    assert not list(data.glob("*incoming*"))


def test_a_pull_is_refused_while_the_database_is_open(checkout, tmp_path):
    data = checkout[0] / "backend" / "data"
    conn = sqlite3.connect(data / "portfolio.db")
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES ('old')")
    conn.commit()
    try:
        done = _pull(checkout, tmp_path)
    finally:
        conn.close()
    assert done.returncode != 0 and "open" in done.stderr
    assert _rows(data / "portfolio.db") == ["old"]


def test_a_pull_with_no_local_database(checkout, tmp_path):
    done = _pull(checkout, tmp_path)
    assert done.returncode == 0, done.stderr
    assert _rows(checkout[0] / "backend" / "data" / "portfolio.db") == ["new"]


# ---------- E4: the way back a failed deploy prints ----------


def _deploy(checkout, local: list[str], on_pi: list[str]):
    repo, bin_dir = checkout
    versions = repo / "backend" / "alembic" / "versions"
    versions.mkdir(parents=True)
    for name in local:
        (versions / name).write_text("")
    for cmd in (["init", "-q"], ["add", "-A"],
                ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    _stub(bin_dir, "ssh", """
        cmd="${@: -1}"
        case "$cmd" in
          *"python -"*) cat >/dev/null; echo predeploy-20260102-030405.db ;;
          *"cat ~/portfolio_app/backend/VERSION"*) echo "abc1234 2026-01-01T00:00:00Z" ;;
          *"alembic/versions"*) printf '%s\\n' $ON_PI __pycache__ ;;
          *"seq 1 30"*) exit 1 ;;
        esac
    """)
    for name in ("npm", "scp", "rsync", "sleep"):
        _stub(bin_dir, name, "exit 0")
    done = subprocess.run(
        ["bash", str(repo / "deploy" / "deploy-to-pi.sh")], capture_output=True, text=True,
        env=_env(bin_dir, ON_PI=" ".join(on_pi), ALLOW_DIRTY="1", ALLOW_UNMERGED="1",
                 SKIP_BUSY_CHECK="1", DRY_RUN="0"),
        stdin=subprocess.DEVNULL, timeout=60,
    )
    assert done.returncode != 0 and "health check failed" in done.stderr, done.stderr
    return done.stderr


def test_without_a_new_migration_the_ways_back_are_as_they_were(checkout):
    out = _deploy(checkout, ["0001_a.py"], ["0001_a.py"])
    assert "restore-on-pi.sh predeploy-20260102-030405.db" in out
    assert "check out the previous commit and deploy again" in out
    assert "migration" not in out


def test_after_a_migration_the_old_code_goes_first_then_this_snapshot(checkout):
    out = _deploy(checkout, ["0001_a.py", "0002_b.py"], ["0001_a.py"])
    code = out.index("git switch --detach abc1234")
    database = out.index("restore-on-pi.sh predeploy-20260102-030405.db")
    assert code < database
    assert "ALLOW_UNMERGED=1 SKIP_BUSY_CHECK=1" in out and "0002_b.py" in out


def test_going_back_across_a_migration_does_not_offer_this_snapshot(checkout):
    out = _deploy(checkout, ["0001_a.py"], ["0001_a.py", "0002_b.py"])
    assert "restore-on-pi.sh predeploy-20260102-030405.db" not in out
    assert "restore-on-pi.sh" in out and "0002_b.py" in out


# ---------- G23: Ctrl+C in run.sh ----------


def test_ctrl_c_stops_run_sh_once(tmp_path):
    root = tmp_path / "app"
    (root / "backend" / ".venv" / "bin").mkdir(parents=True)
    (root / "frontend" / "node_modules").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shutil.copy(ROOT / "run.sh", root / "run.sh")
    _stub(root / "backend" / ".venv" / "bin", "uvicorn", "exec sleep 30")
    _stub(bin_dir, "npm", "exec sleep 30")
    _stub(bin_dir, "curl", "exit 0")
    log = tmp_path / "out"
    with open(log, "w") as out:
        # A session of its own: run.sh signals its whole process group. Ctrl+C
        # is ignored in a job started with "&", and a shell can't trap a signal
        # it was started ignoring: put it back, or the test fails in one.
        proc = subprocess.Popen(
            ["bash", str(root / "run.sh")], env=_env(bin_dir), stdout=out, stderr=out,
            start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        try:
            for _ in range(100):
                if "Press Ctrl+C" in log.read_text():
                    break
                time.sleep(0.05)
            os.killpg(proc.pid, signal.SIGINT)
            proc.wait(timeout=20)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
    assert log.read_text().count("Shutting down") == 1
