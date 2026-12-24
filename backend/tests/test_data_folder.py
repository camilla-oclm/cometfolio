"""The data folder of an installed copy, and the backup before an upgrade."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app import database

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg():
    return Config(str(BACKEND / "alembic.ini"))


@pytest.fixture
def head(cfg):
    return ScriptDirectory.from_config(cfg).get_current_head()


def _database(folder: Path, revision: str | None) -> Path:
    db = folder / "portfolio.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE transactions (id INTEGER PRIMARY KEY, ticker TEXT)")
    conn.execute("INSERT INTO transactions (ticker) VALUES ('ACME')")
    conn.execute("CREATE TABLE alembic_version (version_num TEXT)")
    if revision:
        conn.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    conn.commit()
    conn.close()
    return db


# ---------- where the data lives ----------


def test_without_the_variable_the_data_sits_beside_the_code(monkeypatch):
    monkeypatch.delenv(database.DATA_DIR_ENV, raising=False)
    assert database.data_dir() == BACKEND / "data"
    monkeypatch.setenv(database.DATA_DIR_ENV, "  ")
    assert database.data_dir() == BACKEND / "data"


def test_the_variable_moves_the_data(monkeypatch, tmp_path):
    monkeypatch.setenv(database.DATA_DIR_ENV, str(tmp_path / "elsewhere"))
    assert database.data_dir() == tmp_path / "elsewhere"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(database.DATA_DIR_ENV, "~/mine")
    assert database.data_dir() == tmp_path / "mine"


def test_a_relative_data_folder_is_refused(monkeypatch):
    monkeypatch.setenv(database.DATA_DIR_ENV, "data")
    with pytest.raises(RuntimeError, match="full path"):
        database.data_dir()


def test_a_first_start_makes_a_private_folder_and_a_full_database(tmp_path, head):
    """The real thing, in a process of its own: DATA_DIR is read on import."""
    folder = tmp_path / "share" / "cometfolio"
    subprocess.run(
        [sys.executable, "-c", "from app.database import init_db; init_db()"],
        cwd=BACKEND, check=True, timeout=60, capture_output=True,
        env={**os.environ, database.DATA_DIR_ENV: str(folder)},
    )
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "portfolio.db").stat().st_mode & 0o777 == 0o600
    assert database._stored_revision(folder / "portfolio.db") == (True, head)
    assert not (folder / "backups").exists()  # nothing to save before a first start


# ---------- the backup before an upgrade ----------


def test_an_upgrade_saves_a_private_copy_first(tmp_path, cfg):
    _database(tmp_path, None)
    copy = database.backup_before_upgrade(cfg, tmp_path)
    assert copy is not None and copy.parent == tmp_path / "backups"
    assert copy.stat().st_mode & 0o777 == 0o600
    conn = sqlite3.connect(copy)
    assert conn.execute("SELECT ticker FROM transactions").fetchall() == [("ACME",)]
    conn.close()


def test_nothing_is_copied_when_nothing_changes(tmp_path, cfg, head):
    assert database.backup_before_upgrade(cfg, tmp_path) is None  # no database
    (tmp_path / "portfolio.db").touch()
    assert database.backup_before_upgrade(cfg, tmp_path) is None  # a new, empty one
    (tmp_path / "portfolio.db").unlink()
    _database(tmp_path, head)
    assert database.backup_before_upgrade(cfg, tmp_path) is None  # already current
    assert not (tmp_path / "backups").exists()


def test_a_database_from_a_newer_version_is_refused(tmp_path, cfg):
    db = _database(tmp_path, "9999")
    before = db.read_bytes()
    with pytest.raises(database.NewerDatabaseError, match="newer version"):
        database.backup_before_upgrade(cfg, tmp_path)
    assert db.read_bytes() == before


def test_a_copy_that_fails_stops_the_upgrade(tmp_path, cfg, monkeypatch):
    _database(tmp_path, None)

    def full_disk(_src, dst):
        dst.write_bytes(b"half")
        raise OSError("no space left")

    monkeypatch.setattr("app.services.maintenance.snapshot_db", full_disk)
    with pytest.raises(OSError, match="no space"):
        database.backup_before_upgrade(cfg, tmp_path)
    assert list((tmp_path / "backups").iterdir()) == []  # no half copy left


def test_only_the_last_copies_are_kept_and_other_backups_are_left_alone(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(database, "UPGRADE_BACKUP_KEEP", 2)
    _database(tmp_path, None)
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "portfolio-2026-01-01.db").write_bytes(b"nightly")
    made = [database.backup_before_upgrade(cfg, tmp_path) for _ in range(4)]
    assert sorted(p.name for p in backups.glob("preupgrade-*")) == sorted(p.name for p in made[-2:])
    assert (backups / "portfolio-2026-01-01.db").read_bytes() == b"nightly"
