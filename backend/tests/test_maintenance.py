"""Daily DB backup must be all-or-nothing.

Regression: backup_db used to connect sqlite directly to the final
portfolio-<date>.db path, so a failed/interrupted copy (disk full, power cut)
left a partial file that daily_tasks' exists() gate treated as done —
suppressing every retry for the rest of the day and shipping the corrupt file
to S3.
"""
import sqlite3

import pytest
from sqlalchemy import select

from app.services import maintenance


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    con.close()


def test_backup_success_publishes_valid_file_and_no_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    _make_db(tmp_path / "portfolio.db")
    target = tmp_path / "backups" / "portfolio-2026-07-21.db"

    maintenance.backup_db(target)

    assert target.exists()
    assert not target.with_suffix(".db.tmp").exists()
    con = sqlite3.connect(target)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("SELECT x FROM t").fetchone()[0] == 1
    con.close()


def test_backup_failure_leaves_no_partial_target(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)
    _make_db(tmp_path / "portfolio.db")
    target = tmp_path / "backups" / "portfolio-2026-07-21.db"

    real_connect = sqlite3.connect

    class Boom:
        def __init__(self, path):
            self._c = real_connect(path)  # still creates the temp file on disk

        def backup(self, *a, **k):
            raise sqlite3.OperationalError("disk full")

        def execute(self, *a, **k):
            return self._c.execute(*a, **k)

        def close(self):
            self._c.close()

    monkeypatch.setattr(maintenance.sqlite3, "connect", lambda p, *a, **k: Boom(p))

    with pytest.raises(sqlite3.OperationalError):
        maintenance.backup_db(target)

    # No partial final file (so daily_tasks retries), and the temp is cleaned up.
    assert not target.exists()
    assert not target.with_suffix(".db.tmp").exists()


# ---------- the nightly retention wiring ----------


def test_daily_tasks_prunes_the_price_store_once_a_day(db_session, tmp_path, monkeypatch):
    """The dead-ticker prune runs with news.prune under the same once-a-day
    stamp, and its result is what /api/status shows."""
    from datetime import date, timedelta

    from app.models import PriceBar, WatchlistItem
    from app.services import earnings, news, price_store, transcripts

    db_session.add(WatchlistItem(ticker="NVDA"))
    for ticker in ("NVDA", "ZZZ"):
        db_session.add(PriceBar(ticker=ticker, date=date.today() - timedelta(days=1), close=1.0))
    db_session.commit()

    monkeypatch.setattr(maintenance, "SessionLocal", lambda: db_session)
    monkeypatch.setattr(maintenance, "DATA_DIR", tmp_path)  # no live DB -> no backup
    monkeypatch.setattr(maintenance, "last_prune", None)
    monkeypatch.setattr(maintenance, "last_price_prune", None)
    monkeypatch.setattr(earnings, "ensure_fresh", lambda db: None)
    monkeypatch.setattr(transcripts, "fetch_due", lambda db: None)
    monkeypatch.setattr(news, "prune", lambda db: {})
    calls = []
    real_prune = price_store.prune_untracked
    monkeypatch.setattr(
        price_store, "prune_untracked", lambda db: calls.append(1) or real_prune(db)
    )

    maintenance.daily_tasks()
    maintenance.daily_tasks()  # same day: the stamp holds

    assert calls == [1]
    assert maintenance.last_price_prune["removed"] == {"ZZZ": 1}
    assert maintenance.last_prune == date.today().isoformat()
    assert set(db_session.scalars(select(PriceBar.ticker)).all()) == {"NVDA"}
