"""deploy/restore_db.py: put a local snapshot back as the live database.

The script runs on the Pi, with the service stopped; these tests drive it on a
temp folder. Generic data only.
"""
import gzip
import importlib.util
import sqlite3
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "restore_db", Path(__file__).resolve().parents[2] / "deploy" / "restore_db.py"
)
restore_db = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(restore_db)


def _make_db(path: Path, value: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (value,))
    conn.commit()
    conn.close()


def _value(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT v FROM t").fetchone()[0]
    finally:
        conn.close()


@pytest.fixture()
def data_dir(tmp_path):
    (tmp_path / "backups").mkdir()
    _make_db(tmp_path / "portfolio.db", "live")
    return tmp_path


def test_restores_a_good_db_and_snapshots_the_current_one(data_dir):
    _make_db(data_dir / "backups" / "portfolio-2026-11-01.db", "old")
    (data_dir / "portfolio.db-wal").write_bytes(b"stale")
    (data_dir / "portfolio.db-shm").write_bytes(b"stale")

    assert restore_db.main(["--data-dir", str(data_dir), "portfolio-2026-11-01.db"]) == 0

    assert _value(data_dir / "portfolio.db") == "old"
    assert not (data_dir / "portfolio.db-wal").exists()
    assert not (data_dir / "portfolio.db-shm").exists()
    pre = list((data_dir / "backups").glob("prerestore-*.db"))
    assert len(pre) == 1 and _value(pre[0]) == "live"
    # the chosen backup is untouched, and no temp leftovers remain
    assert _value(data_dir / "backups" / "portfolio-2026-11-01.db") == "old"
    assert [p.name for p in data_dir.iterdir() if p.name.startswith(("restore-", "portfolio.db."))] == []


def test_restores_a_gzipped_backup(data_dir):
    plain = data_dir / "plain.db"
    _make_db(plain, "from-gz")
    with open(plain, "rb") as src, gzip.open(data_dir / "backups" / "portfolio-2026-11-02.db.gz", "wb") as dst:
        dst.write(src.read())
    plain.unlink()

    assert restore_db.main(["--data-dir", str(data_dir), "portfolio-2026-11-02.db.gz"]) == 0
    assert _value(data_dir / "portfolio.db") == "from-gz"


def test_corrupt_file_is_refused_and_nothing_changes(data_dir, capsys):
    (data_dir / "backups" / "bad.db").write_bytes(b"this is not a sqlite file" * 100)

    assert restore_db.main(["--data-dir", str(data_dir), "bad.db"]) == 1

    assert _value(data_dir / "portfolio.db") == "live"
    assert list((data_dir / "backups").glob("prerestore-*")) == []
    assert "integrity_check" in capsys.readouterr().err


def test_corrupt_gzip_is_refused(data_dir):
    (data_dir / "backups" / "bad.db.gz").write_bytes(b"not gzip at all")
    assert restore_db.main(["--data-dir", str(data_dir), "bad.db.gz"]) == 1
    assert _value(data_dir / "portfolio.db") == "live"


def test_missing_file_is_refused(data_dir):
    assert restore_db.main(["--data-dir", str(data_dir), "nope.db"]) == 1
    assert _value(data_dir / "portfolio.db") == "live"


@pytest.mark.parametrize(
    "name",
    ["../portfolio.db", "../../etc/passwd.db", "sub/x.db", "/etc/passwd", "..", ".hidden.db", "x.txt", ""],
)
def test_names_that_are_not_plain_backup_files_are_refused(data_dir, name):
    # Even if the target exists (the live DB is one level up), it is refused.
    assert restore_db.main(["--data-dir", str(data_dir), name]) == 1
    assert _value(data_dir / "portfolio.db") == "live"
    assert list((data_dir / "backups").glob("prerestore-*")) == []


def test_a_symlink_in_backups_is_refused(data_dir):
    (data_dir / "backups" / "link.db").symlink_to(data_dir / "portfolio.db")
    assert restore_db.main(["--data-dir", str(data_dir), "link.db"]) == 1
    assert list((data_dir / "backups").glob("prerestore-*")) == []
