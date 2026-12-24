#!/usr/bin/env bash
# Put a LOCAL snapshot from the Pi's data/backups/ back as the live database.
# Run from the laptop. It stops the service, runs deploy/restore_db.py on the
# Pi (which snapshots the current DB to backups/prerestore-*.db, checks the
# chosen file and puts it in place), starts the service and health-checks it.
#
#   CONFIRM=yes PI=pi@my-pi ./deploy/restore-on-pi.sh predeploy-20261114-101500.db
#
# Needs CONFIRM=yes, because it replaces the live database. DRY_RUN=1 prints
# the remote steps without running ssh. To restore from S3 instead, see
# deploy/README.md, "Restore".
set -euo pipefail

PI="${PI:-pi@my-pi}"
cd "$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=deploy/common.sh
. deploy/common.sh

die() { echo "ERROR: $*" >&2; exit 1; }

[ "$#" -eq 1 ] || die "usage: CONFIRM=yes $0 <backup file name in data/backups/, .db or .db.gz>"
NAME="$1"
# A plain file name only. (restore_db.py checks again on the Pi.)
case "$NAME" in
  ''|.*|*[!A-Za-z0-9._-]*) die "'$NAME' is not a plain backup file name" ;;
esac
case "$NAME" in
  *.db|*.db.gz) ;;
  *) die "'$NAME' must end in .db or .db.gz" ;;
esac

if [ "${CONFIRM:-}" != "yes" ] && ! is_dry; then
  echo "This stops the service on $PI and REPLACES the live database with $NAME."
  echo "The current database is first saved to backups/prerestore-<stamp>.db."
  echo "Run again with CONFIRM=yes to go ahead (or DRY_RUN=1 to see the steps)."
  exit 1
fi

RESTORE_PY="$(cat deploy/restore_db.py)"

echo "==> 1. Stop the service"
remote 'systemctl --user stop portfolio.service' || die "could not stop the service; nothing was changed"

echo "==> 2. Restore $NAME (snapshot of the current DB first)"
RESTORE_OK=1
remote_stdin "~/portfolio_app/backend/.venv/bin/python - $NAME" "$RESTORE_PY" || RESTORE_OK=0

echo "==> 3. Start the service"
remote 'systemctl --user start portfolio.service' || die "could not start the service: start it by hand (systemctl --user start portfolio.service)"

if [ "$RESTORE_OK" != "1" ]; then
  echo "ERROR: the restore was refused or failed (see above); the previous database is back in use." >&2
  exit 1
fi

echo "==> 4. Health check"
if ! health_wait; then
  echo "ERROR: no answer from /api/health within 30 s. Last 30 log lines:" >&2
  ssh "${SSH_OPTS[@]}" "$PI" 'journalctl --user -u portfolio.service -n 30 --no-pager' >&2 || true
  echo "The database you replaced is in backups/prerestore-*.db on the Pi (restore it the same way)." >&2
  exit 1
fi
if is_dry; then
  echo "==> DRY_RUN done: nothing was sent to the Pi."
else
  echo "==> Restored $NAME and the app answers on the Pi."
fi
