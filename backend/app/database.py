"""SQLite database setup.

The DB file lives in the data folder: $PORTFOLIO_DATA_DIR when it is set (an
installed copy keeps its data away from the code, so an update or an uninstall
never touches it), else backend/data/ of the checkout (gitignored).

The DB runs in WAL mode (set on every connection below) so the 3x sweep/lens
workers can read while one commits. WAL keeps live state in portfolio.db-wal /
-shm siblings — snapshots must go through the sqlite backup API (all existing
paths do: maintenance.backup_db, the deploy script, the README flow); never
copy the bare .db file by hand.

The database and its backups are private to the service's user (mode 600,
backups/ 700): the file holds every figure plus the stored API key and
webhook. ``secure_data_dir`` creates the database file that way before the
first connection (SQLite gives its -wal / -shm files the database file's own
mode) and tightens what an older version left readable; it runs at startup
and does not depend on the service's umask.
"""
import logging
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

log = logging.getLogger(__name__)

DATA_DIR_ENV = "PORTFOLIO_DATA_DIR"


def data_dir() -> Path:
    """$PORTFOLIO_DATA_DIR, or data/ beside the code. A relative path is
    refused: it would mean another folder, and another empty database, for
    every place the app is started from."""
    configured = os.environ.get(DATA_DIR_ENV, "").strip()
    if not configured:
        return Path(__file__).resolve().parent.parent / "data"
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise RuntimeError(f"{DATA_DIR_ENV} must be a full path, not {configured!r}")
    return path


DATA_DIR = data_dir()
DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
DATABASE_URL = f"sqlite:///{DATA_DIR / 'portfolio.db'}"
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, _connection_record):
    """WAL lets concurrent workers read while one commits; busy_timeout makes
    a second writer wait (up to 5s — ~100x the longest real commit) instead of
    raising 'database is locked' immediately; synchronous=NORMAL is the
    standard WAL pairing (fsync at checkpoints, not every commit — a power cut
    can lose the last moments but never corrupts)."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


class Base(DeclarativeBase):
    pass


# ---------- the write generation (2026-11-14 review C8) ----------
#
# A process-wide count of transactions that wrote to the database, bumped
# AFTER each one ends. This app is the database's only writer and every
# write goes through an ORM Session (flushed objects, or session.execute of
# an INSERT / UPDATE / DELETE / upsert), so a read that starts after a
# write's response was sent always sees a higher number than any read that
# started before the write: a cache keyed on it (advice.shared_scorecard)
# can never serve what was read before the write. A transaction that only
# read never bumps it. A rolled-back write bumps it too (whatever it
# flushed may have been read in its own session), which costs nothing but
# a rebuild. Per thread, the bumps this thread caused are counted as well,
# so a build can tell its own writes (the price store saving a closes delta
# while the build reads) from anybody else's.

_write_lock = threading.Lock()
_write_generation = 0
_own_writes = threading.local()
_WROTE = "portfolio_wrote"  # Session.info flag: this transaction wrote


def write_generation() -> int:
    """How many writing transactions have ended in this process so far."""
    return _write_generation


def own_writes() -> int:
    """How many of those ended in the calling thread."""
    return getattr(_own_writes, "count", 0)


def bump_write_generation() -> None:
    global _write_generation
    with _write_lock:
        _write_generation += 1
    _own_writes.count = own_writes() + 1


@event.listens_for(Session, "after_flush")
def _flushed(session, _flush_context) -> None:
    # A flush runs only with pending inserts, updates or deletes.
    session.info[_WROTE] = True


@event.listens_for(Session, "do_orm_execute")
def _executed(state) -> None:
    # session.execute(insert/update/delete/upsert) writes without a flush.
    if not state.is_select:
        state.session.info[_WROTE] = True


@event.listens_for(Session, "after_transaction_end")
def _transaction_ended(session, transaction) -> None:
    # The outermost transaction only: it ends after the database commit (or
    # the rollback, or the close) has happened.
    if transaction.parent is None and session.info.pop(_WROTE, False):
        bump_write_generation()


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_private_file(path: Path) -> bool:
    """Create ``path`` empty with mode 600 unless it exists; True when it
    was created. The mode is set on the open file, so no other user can
    open it in between, whatever the umask."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
    except FileExistsError:
        return False
    try:
        os.fchmod(fd, PRIVATE_FILE_MODE)
    finally:
        os.close(fd)
    return True


def make_private_dir(path: Path) -> None:
    """Create ``path`` (and its parents) if missing, then set it to 700."""
    path.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
    os.chmod(path, PRIVATE_DIR_MODE)


def _tighten(path: Path, mode: int) -> None:
    try:
        if path.is_symlink() or not path.exists():
            return
        if os.stat(path).st_mode & 0o777 != mode:
            os.chmod(path, mode)
    except OSError as exc:  # another user's file: say so, never stop the start
        log.warning("could not set %s to %o: %s", path, mode, exc)


def secure_data_dir(data_dir: Path | None = None) -> None:
    """Make the database files and backups private (see the module doc).

    Creates an empty portfolio.db with mode 600 when there is none, so the
    first connection (and the -wal / -shm files SQLite then creates) never
    starts world-readable; sets an existing database and its sidecars to
    600, and backups/ to 700 with every file in it 600. Nothing is renamed,
    moved or rewritten: a backup job reads them as the same user."""
    data_dir = DATA_DIR if data_dir is None else data_dir
    db = data_dir / "portfolio.db"
    if create_private_file(db):
        log.info("created %s with mode 600", db)
    for name in ("portfolio.db", "portfolio.db-wal", "portfolio.db-shm", "portfolio.db-journal"):
        _tighten(data_dir / name, PRIVATE_FILE_MODE)
    backups = data_dir / "backups"
    if backups.is_dir() and not backups.is_symlink():
        _tighten(backups, PRIVATE_DIR_MODE)
        for entry in backups.iterdir():
            if entry.is_file() and not entry.is_symlink():
                _tighten(entry, PRIVATE_FILE_MODE)


# ---------- the backup before an upgrade ----------

UPGRADE_BACKUP_KEEP = 10


class NewerDatabaseError(RuntimeError):
    """The database was last opened by a newer version of the app."""


def _stored_revision(db: Path) -> tuple[bool, str | None]:
    """(has the app's tables, Alembic revision) of a database file."""
    conn = sqlite3.connect(db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        row = None
        if "alembic_version" in tables:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        return bool(tables - {"alembic_version"}), row[0] if row else None
    finally:
        conn.close()


def backup_before_upgrade(cfg, folder: Path | None = None) -> Path | None:
    """Copy the database to backups/ when this start is about to change its
    tables; the path of the copy, or None when there is nothing to change.

    An upgrade has no way back of its own, so a copy that fails stops the
    start: the old data stays as it was. A database from a newer version is
    refused with a sentence that says so (Alembic's own error names only an
    unknown revision)."""
    from alembic.script import ScriptDirectory

    folder = DATA_DIR if folder is None else folder
    db = folder / "portfolio.db"
    if not db.exists() or db.stat().st_size == 0:
        return None
    has_tables, stored = _stored_revision(db)
    if not has_tables:
        return None
    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    if stored == head:
        return None
    if stored is not None and stored not in {r.revision for r in script.walk_revisions()}:
        raise NewerDatabaseError(
            f"The database in {folder} was made by a newer version of the app (revision {stored}, "
            f"this version knows up to {head}). Nothing was changed. Update the app, or restore a "
            "backup from before that version."
        )

    from app.services.maintenance import snapshot_db

    backups = folder / "backups"
    make_private_dir(backups)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = backups / f"preupgrade-{stamp}-from-{stored or 'none'}.db"
    try:
        snapshot_db(db, target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    for old in sorted(backups.glob("preupgrade-*.db"))[:-UPGRADE_BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    log.warning("database upgrade %s -> %s: copy saved as %s", stored, head, target.name)
    return target


def init_db() -> None:
    """Bring the schema to the latest Alembic revision.

    A new database gets every table, an existing one the revisions it lacks,
    after a copy of it was saved (backup_before_upgrade).
    The data folder is made private first, before the first connection can
    create the file.
    """
    from alembic import command
    from alembic.config import Config

    secure_data_dir()
    cfg = Config(str(Path(__file__).resolve().parent.parent / "alembic.ini"))
    backup_before_upgrade(cfg)
    command.upgrade(cfg, "head")
