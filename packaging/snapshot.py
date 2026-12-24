#!/usr/bin/env python3
"""Copy a live SQLite database: snapshot.py SOURCE TARGET

Through SQLite's own backup, so it is safe while the app runs. The copy is
private to its owner (mode 600) and is deleted again unless it passes an
integrity check. Uses only the standard library.
"""
import os
import sqlite3
import sys


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = sys.argv[1:]
    if not os.path.isfile(source):
        print(f"no database at {source}", file=sys.stderr)
        return 1
    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        src, dst = sqlite3.connect(source), sqlite3.connect(target)
        try:
            src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()
        finally:
            dst.close()
            src.close()
        if result != ("ok",):
            raise sqlite3.DatabaseError(f"the copy failed its check: {result}")
    except (sqlite3.Error, OSError) as exc:
        os.unlink(target)
        print(f"backup failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
