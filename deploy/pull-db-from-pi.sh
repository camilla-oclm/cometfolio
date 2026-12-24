#!/usr/bin/env bash
# Refresh the laptop's DEV database from the Pi's LIVE data, so you develop
# against realistic data. Takes a consistent hot snapshot on the Pi, backs up
# the current local dev DB, then pulls.
#
# Stop any local dev server (run.sh) first: the script refuses while the DB is
# open. The download lands beside the dev DB and takes its place only once it is
# complete and passes an integrity check, so a failed pull changes nothing.
#
#   PI=pi@my-pi ./deploy/pull-db-from-pi.sh
set -euo pipefail

PI="${PI:-pi@my-pi}"
cd "$(cd "$(dirname "$0")/.." && pwd)"
LOCAL_DB="backend/data/portfolio.db"
KEEP_BEFORE_PULL=3

# The snapshot holds real financial data: it lives in a private (0600) temp
# file in the Pi's home folder, never in world-readable /tmp, and is removed
# when this script ends, whether the copy worked or not.
REMOTE_TMP=""
INCOMING="$LOCAL_DB.incoming"
SAFETY_TMP=""
cleanup() {
  rm -f -- "$INCOMING" "$INCOMING-wal" "$INCOMING-shm" ${SAFETY_TMP:+"$SAFETY_TMP"}
  if [ -n "$REMOTE_TMP" ]; then
    ssh "$PI" "rm -f '$REMOTE_TMP'" || echo "  warning: could not remove $REMOTE_TMP on the Pi" >&2
  fi
}
trap cleanup EXIT

# Refuse while a process holds the dev DB (a dev server left running): it would
# go on writing into the file being replaced. Linux only (/proc).
refuse_if_open() {
  if python3 -I - "$LOCAL_DB" <<'PY'
import glob, os, sys
db = os.path.realpath(sys.argv[1])
targets = {db, db + "-wal", db + "-shm"}
for fd in glob.glob("/proc/[0-9]*/fd/*"):
    try:
        if os.readlink(fd) in targets:
            sys.exit(0)
    except OSError:
        pass
sys.exit(1)
PY
  then
    echo "ERROR: $LOCAL_DB is open in a running process: stop the dev server (run.sh) first." >&2
    exit 1
  fi
}
refuse_if_open
mkdir -p backend/data

echo "==> Hot-snapshot the Pi's live DB"
REMOTE_TMP=$(ssh "$PI" 'umask 077; mktemp "$HOME/portfolio-pull.XXXXXX"')
ssh "$PI" "REMOTE_TMP='$REMOTE_TMP' ~/portfolio_app/backend/.venv/bin/python - <<'PY'
import os, pathlib, sqlite3
data = pathlib.Path.home() / 'portfolio_app' / 'backend' / 'data'
src = sqlite3.connect(data / 'portfolio.db')
out = sqlite3.connect(os.environ['REMOTE_TMP']); src.backup(out); out.close(); src.close()
print('  snapshot ready')
PY"

echo "==> Pulling snapshot"
rm -f -- "$INCOMING"
rsync -a "$PI:$REMOTE_TMP" "$INCOMING"
# immutable=1: a plain open of a WAL database would leave -wal / -shm beside it.
python3 -I - "$INCOMING" <<'PY'
import pathlib, sqlite3, sys
uri = pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro&immutable=1"
try:
    ok = sqlite3.connect(uri, uri=True).execute("PRAGMA integrity_check").fetchall() == [("ok",)]
except sqlite3.Error:
    ok = False
if not ok:
    sys.exit("ERROR: the pulled file is not a sound database; the dev DB is unchanged.")
PY

refuse_if_open
if [ -f "$LOCAL_DB" ]; then
  ts=$(date +%Y%m%d-%H%M%S)
  SAFETY_TMP="backend/data/dev-before-pull-$ts.db.tmp"
  # Through the sqlite backup API: rows still in the -wal (a dev server that was
  # killed) are part of the database, and a file copy would miss them.
  (umask 077; python3 -I - "$LOCAL_DB" "$SAFETY_TMP" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close()
src.close()
PY
  )
  mv -- "$SAFETY_TMP" "backend/data/dev-before-pull-$ts.db"
  echo "==> Backed up local dev DB -> dev-before-pull-$ts.db"
fi

# The old -wal / -shm go first: SQLite would apply them to the new file.
rm -f -- "$LOCAL_DB-wal" "$LOCAL_DB-shm"
mv -f -- "$INCOMING" "$LOCAL_DB"
echo "==> Pulled snapshot -> $LOCAL_DB"

# Only after a successful pull: keep the newest few safety copies (the names
# carry a sortable timestamp), drop the rest.
{ ls -1r backend/data/dev-before-pull-*.db 2>/dev/null || true; } | tail -n +$((KEEP_BEFORE_PULL + 1)) | while read -r old; do
  rm -f -- "$old"
  echo "==> Removed old safety copy $old"
done

echo "==> Done. Local dev DB now mirrors the Pi's live data."
