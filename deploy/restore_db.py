#!/usr/bin/env python3
"""Put a local backup snapshot back as the live database.

Runs ON THE PI with the venv's python, normally through deploy/restore-on-pi.sh.
The service MUST be stopped first: this script does not stop or start anything.

    restore_db.py [--data-dir DIR] BACKUP_NAME

BACKUP_NAME is a plain file name inside <data-dir>/backups/ (.db or .db.gz).
Steps, in order (nothing is changed until the chosen file passed its check):
  1. snapshot the current database to backups/prerestore-<stamp>.db
     (sqlite backup API, safe for a WAL database);
  2. PRAGMA integrity_check on the chosen file (a .gz is unpacked to a temp
     file first);
  3. put it in place as portfolio.db and remove stale portfolio.db-wal / -shm.
Exit 0 on success, 1 on any refusal or failure.
"""
import argparse
import datetime
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path


class RestoreError(Exception):
    pass


def _integrity_ok(path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return False
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        return rows == [("ok",)]
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _resolve_backup(backups: Path, name: str) -> Path:
    # A plain file name only: no separators, no "..", no leading dot.
    if (
        not name
        or name in (".", "..")
        or name != os.path.basename(name)
        or "/" in name
        or "\\" in name
        or "\0" in name
        or name.startswith(".")
    ):
        raise RestoreError(f"refusing {name!r}: give a plain file name from backups/")
    if not (name.endswith(".db") or name.endswith(".db.gz")):
        raise RestoreError(f"refusing {name!r}: expected a .db or .db.gz file")
    path = backups / name
    if path.is_symlink() or not path.is_file():
        raise RestoreError(f"{name!r} is not a plain file in {backups}")
    if path.resolve().parent != backups.resolve():
        raise RestoreError(f"{name!r} is not inside {backups}")
    return path


def restore(data_dir: Path, name: str) -> list[str]:
    log: list[str] = []
    data_dir = Path(data_dir)
    backups = data_dir / "backups"
    if not backups.is_dir():
        raise RestoreError(f"no backups folder at {backups}")
    chosen = _resolve_backup(backups, name)
    live = data_dir / "portfolio.db"

    tmp_dir = Path(tempfile.mkdtemp(prefix="restore-", dir=data_dir))
    try:
        # 1. Check the chosen file first, working on a private copy so the
        #    backup itself is never opened for writing.
        candidate = tmp_dir / "candidate.db"
        if chosen.name.endswith(".gz"):
            try:
                with gzip.open(chosen, "rb") as src, open(candidate, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            except (OSError, EOFError) as exc:
                raise RestoreError(f"cannot unpack {chosen.name}: {exc}")
        else:
            shutil.copyfile(chosen, candidate)
        if not _integrity_ok(candidate):
            raise RestoreError(f"{chosen.name} failed PRAGMA integrity_check; nothing changed")
        log.append(f"checked {chosen.name}: integrity ok")

        # 2. Snapshot the current database (backup API, WAL-safe).
        if live.exists():
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            pre = backups / f"prerestore-{stamp}.db"
            src = sqlite3.connect(live)
            try:
                out = sqlite3.connect(pre)
                try:
                    src.backup(out)
                finally:
                    out.close()
            finally:
                src.close()
            log.append(f"snapshot of the current database -> backups/{pre.name}")
        else:
            log.append("no current database to snapshot")

        # 3. Swap in. Same folder, so os.replace is atomic.
        staged = data_dir / "portfolio.db.restoring"
        shutil.copyfile(candidate, staged)
        os.replace(staged, live)
        for suffix in ("-wal", "-shm"):
            stale = data_dir / ("portfolio.db" + suffix)
            if stale.exists():
                stale.unlink()
                log.append(f"removed stale {stale.name}")
        log.append(f"restored {chosen.name} -> portfolio.db")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return log


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--data-dir",
        default=str(Path.home() / "portfolio_app" / "backend" / "data"),
        help="the app's data folder (default: ~/portfolio_app/backend/data)",
    )
    parser.add_argument("backup", help="file name inside <data-dir>/backups/ (.db or .db.gz)")
    args = parser.parse_args(argv)
    try:
        for line in restore(Path(args.data_dir), args.backup):
            print("  " + line)
    except RestoreError as exc:
        print(f"restore refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as exc:
        print(f"restore failed: {exc}", file=sys.stderr)
        return 1
    print("  done. Start the service and check /api/health.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
