"""The Settings page's Download backup: a fresh, gzipped snapshot of the
whole database, streamed as an attachment (2026-11-14 review F7).

The file holds everything, the stored API key and webhook included, which is
why the route only answers a same-origin browser request (routers/backup.py).
Here:

- the snapshot goes through the sqlite backup API (the database is in WAL
  mode: never copy the file) and must pass PRAGMA integrity_check
  (``maintenance.snapshot_db``, shared with the nightly backup);
- it is gzipped into a second temp file in 1 MB pieces and then streamed
  from disk: the real database runs to about 125 MB, so it is never held in
  memory, and the work runs in the route's worker thread, off the event
  loop;
- every temp file is mode 600 and lives in the data folder (the database's
  own disk; the system temp folder may be RAM) under ``portfolio.db-download-*``:
  no existing glob takes that name. The nightly prune and /api/status read
  ``backups/portfolio-*.db``, a backup job may ship ``backups/*.db`` elsewhere, and
  its state archive skips ``*/portfolio.db-*``. They are removed when the
  response is done, fails or is cut off, and a crash's leftovers at the
  next start (``remove_leftovers``);
- one download at a time: a second request while one is being prepared or
  sent gets ``Busy`` (the route answers 409) instead of a second 125 MB copy.

Restore stays deploy/restore-on-pi.sh, which takes the .db.gz as it is.
"""
from __future__ import annotations

import gzip
import logging
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path

from starlette.responses import FileResponse
from starlette.types import Receive, Scope, Send

from app.database import DATA_DIR, create_private_file
from app.services import maintenance

log = logging.getLogger(__name__)

TEMP_PREFIX = "portfolio.db-download-"
GZIP_LEVEL = 6  # gzip's own default: most of level 9's size at a fraction of the time
COPY_CHUNK_BYTES = 1 << 20

_busy = threading.Lock()


class Busy(Exception):
    """Another download is being prepared or sent."""


class _TempFileResponse(FileResponse):
    """A FileResponse that calls ``cleanup`` once the response is over:
    sent, failed, or cut off by the client going away."""

    def __init__(self, path: Path, cleanup, **kwargs):
        super().__init__(path, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # No "pathsend": with it the server would read the file after this
        # call returned, and the cleanup below would race it.
        extensions = {k: v for k, v in scope.get("extensions", {}).items() if k != "http.response.pathsend"}
        try:
            await super().__call__({**scope, "extensions": extensions}, receive, send)
        finally:
            self._cleanup()


def _temp_path(suffix: str) -> Path:
    return DATA_DIR / f"{TEMP_PREFIX}{secrets.token_hex(6)}{suffix}"


def prepare() -> FileResponse:
    """Snapshot, check and gzip the database; return the response that
    streams it and then removes it. Raises Busy while another download
    runs, FileNotFoundError without a database, and whatever the snapshot
    or the gzip raised (nothing is left behind then)."""
    if not _busy.acquire(blocking=False):
        raise Busy
    made: list[Path] = []
    finished = False

    def cleanup() -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        try:
            for path in made:
                path.unlink(missing_ok=True)
                # SQLite's rollback journal of the snapshot, if a failure left one.
                path.with_name(path.name + "-journal").unlink(missing_ok=True)
        finally:
            _busy.release()

    try:
        source = DATA_DIR / "portfolio.db"
        if not source.is_file():
            raise FileNotFoundError("no database to back up")
        snapshot = _temp_path(".snapshot")
        made.append(snapshot)
        maintenance.snapshot_db(source, snapshot)
        packed = _temp_path(".gz")
        made.append(packed)
        create_private_file(packed)
        # No file name in the gzip header (like `gzip -n`): gunzip names the
        # result after the download, portfolio-backup-<stamp>.db.
        with (
            open(snapshot, "rb") as src,
            open(packed, "wb") as raw,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=GZIP_LEVEL) as out,
        ):
            shutil.copyfileobj(src, out, COPY_CHUNK_BYTES)
        snapshot.unlink()  # free its disk space before the long send
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        log.info("backup download prepared (%d bytes gzipped)", packed.stat().st_size)
        return _TempFileResponse(
            packed,
            cleanup,
            media_type="application/gzip",
            filename=f"portfolio-backup-{stamp}.db.gz",
            headers={"Cache-Control": "no-store"},
        )
    except BaseException:
        cleanup()
        raise


def remove_leftovers() -> None:
    """Delete temp files a crash left mid-download (called at startup, when
    no download can be running)."""
    for path in DATA_DIR.glob(TEMP_PREFIX + "*"):
        try:
            path.unlink()
            log.info("removed a leftover backup download file: %s", path.name)
        except OSError as exc:
            log.warning("could not remove %s: %s", path.name, exc)
