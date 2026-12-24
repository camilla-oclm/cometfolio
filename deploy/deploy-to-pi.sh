#!/usr/bin/env bash
# Deploy the Portfolio dashboard to the Pi, in this order:
#   1. preflight   clean tree, HEAD == the pushed default branch, prod idle
#   2. build       the web app here + backend/VERSION
#   3. back up     the live DB on the Pi, BEFORE anything is copied
#   4. packages    save the current versions, install backend/requirements.lock
#   5. copy        the code, then the built web files
#   6. restart     then a health check; on failure print the ways back (which
#                  differ when the deploy brought a new database migration)
# It never touches the Pi's data folder except to add the pre-deploy snapshot.
#
#   PI=pi@my-pi ./deploy/deploy-to-pi.sh
#
# Overrides (each skips one check):
#   ALLOW_DIRTY=1      deploy with uncommitted changes
#   ALLOW_UNMERGED=1   deploy a HEAD that is not the pushed default branch
#   SKIP_BUSY_CHECK=1  do not look at the One Button / AI-task state on prod
#   DRY_RUN=1          preflight + build + VERSION, then PRINT the remote steps
#                      (no ssh, rsync or scp is started)
#   PORTFOLIO_URL      where prod answers (default the Tailscale address)
#   DEFAULT_BRANCH     the branch HEAD must equal (default below)
set -euo pipefail

PI="${PI:-pi@my-pi}"
PORTFOLIO_URL="${PORTFOLIO_URL:-https://my-pi.example.ts.net}"
DEFAULT_BRANCH="${DEFAULT_BRANCH:-main}"
cd "$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=deploy/common.sh
. deploy/common.sh

die() { echo "ERROR: $*" >&2; exit 1; }

# The pre-deploy snapshot, taken with the sqlite backup API (the DB is in WAL
# mode, so never copy the file). File names and "last 10 kept" are unchanged.
read -r -d '' BACKUP_PY <<'PY' || true
import sqlite3, datetime, pathlib, sys
data = pathlib.Path.home() / "portfolio_app" / "backend" / "data"
live = data / "portfolio.db"
if not live.is_file():
    sys.exit("no live database at " + str(live))
bdir = data / "backups"; bdir.mkdir(exist_ok=True)
stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
dst = bdir / ("predeploy-" + stamp + ".db")
src = sqlite3.connect(live)
out = sqlite3.connect(dst); src.backup(out); out.close(); src.close()
for old in sorted(bdir.glob("predeploy-*.db"))[:-10]:
    old.unlink()
print(dst.name)
PY

# json_get KEY : read JSON on stdin, print d[KEY] ("null" for JSON null).
json_get() {
  python3 -c 'import sys, json; v = json.load(sys.stdin)[sys.argv[1]]; print("null" if v is None else v)' "$1"
}

echo "==> 1. Preflight"
if [ "${ALLOW_DIRTY:-0}" = "1" ]; then
  echo "  working tree check skipped (ALLOW_DIRTY=1)"
else
  if [ -n "$(git status --porcelain)" ]; then
    git status --short >&2
    die "the working tree has uncommitted or untracked files (commit them, or ALLOW_DIRTY=1)"
  fi
  echo "  working tree clean"
fi

if [ "${ALLOW_UNMERGED:-0}" = "1" ]; then
  echo "  merged-branch check skipped (ALLOW_UNMERGED=1)"
else
  git fetch -q origin || die "git fetch failed: cannot check HEAD against origin/$DEFAULT_BRANCH"
  head_sha="$(git rev-parse HEAD)"
  main_sha="$(git rev-parse --verify -q "origin/$DEFAULT_BRANCH")" || die "origin/$DEFAULT_BRANCH not found"
  if [ "$head_sha" != "$main_sha" ]; then
    die "HEAD ($head_sha) is not origin/$DEFAULT_BRANCH ($main_sha): merge and pull first, or ALLOW_UNMERGED=1"
  fi
  echo "  HEAD equals origin/$DEFAULT_BRANCH"
fi

if [ "${SKIP_BUSY_CHECK:-0}" = "1" ]; then
  echo "  prod idle check skipped (SKIP_BUSY_CHECK=1)"
else
  orch="$(curl -fsS --max-time 15 "$PORTFOLIO_URL/api/orchestrator")" \
    || die "cannot reach $PORTFOLIO_URL/api/orchestrator, so prod's state is unknown (fix the connection, or SKIP_BUSY_CHECK=1)"
  status="$(curl -fsS --max-time 15 "$PORTFOLIO_URL/api/status")" \
    || die "cannot reach $PORTFOLIO_URL/api/status, so prod's state is unknown (fix the connection, or SKIP_BUSY_CHECK=1)"
  running="$(printf '%s' "$orch" | json_get running)" \
    || die "unexpected answer from /api/orchestrator (no 'running' field)"
  busy="$(printf '%s' "$status" | json_get llm_busy)" \
    || die "unexpected answer from /api/status (no 'llm_busy' field)"
  [ "$running" = "False" ] || die "a One Button run is going on prod (running=$running): a restart would cut it. Wait, or SKIP_BUSY_CHECK=1"
  [ "$busy" = "null" ] || die "an AI task is running on prod ($busy): a restart would cut it. Wait, or SKIP_BUSY_CHECK=1"
  echo "  prod is idle"
fi

echo "==> 2. Build"
npm --prefix frontend ci
npm --prefix frontend run build
VERSION_LINE="$(git rev-parse --short HEAD) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf '%s\n' "$VERSION_LINE" > backend/VERSION
echo "  backend/VERSION: $VERSION_LINE"

# Where things stand if a step fails (printed by the failure paths below).
PREV_PKGS_WAY_BACK="  previous packages:  ssh $PI '~/portfolio_app/backend/.venv/bin/pip install -r ~/portfolio_app/backend/requirements.prev.txt' && ssh $PI 'systemctl --user restart portfolio.service'"

echo "==> 3. Back up the live database on the Pi (before anything is copied)"
if is_dry; then
  remote_stdin '~/portfolio_app/backend/.venv/bin/python -' "$BACKUP_PY"
  SNAPSHOT="predeploy-<stamp>.db"
else
  SNAPSHOT="$(remote_stdin '~/portfolio_app/backend/.venv/bin/python -' "$BACKUP_PY")" \
    || die "the database backup failed; nothing was copied or changed on the Pi"
  case "$SNAPSHOT" in
    predeploy-*.db) echo "  backed up -> $SNAPSHOT" ;;
    *) die "the database backup gave an unexpected answer ('$SNAPSHOT'); nothing was copied" ;;
  esac
fi
DB_WAY_BACK="  database snapshot:  CONFIRM=yes PI=$PI ./deploy/restore-on-pi.sh $SNAPSHOT"

# What the Pi runs now, read before step 5 overwrites it: the failure path
# needs the previous commit, and whether the migrations differ.
NEW_MIGRATIONS=""
GONE_MIGRATIONS=""
PREV_COMMIT=""
if ! is_dry; then
  PREV_COMMIT="$(remote 'cat ~/portfolio_app/backend/VERSION 2>/dev/null || true' | cut -d' ' -f1)" \
    || die "could not read the Pi's VERSION; nothing was copied"
  pi_migrations="$(remote 'ls ~/portfolio_app/backend/alembic/versions')" \
    || die "could not list the Pi's migrations; nothing was copied"
  pi_migrations="$(printf '%s\n' "$pi_migrations" | grep '\.py$' | LC_ALL=C sort)" || true
  our_migrations="$(cd backend/alembic/versions && printf '%s\n' *.py | LC_ALL=C sort)"
  NEW_MIGRATIONS="$(LC_ALL=C comm -23 <(printf '%s\n' "$our_migrations") <(printf '%s\n' "$pi_migrations") | xargs)"
  GONE_MIGRATIONS="$(LC_ALL=C comm -13 <(printf '%s\n' "$our_migrations") <(printf '%s\n' "$pi_migrations") | xargs)"
fi

echo "==> 4. Packages (backend/requirements.lock, installed in place in the existing venv)"
if is_dry; then
  echo "  [dry-run] scp backend/requirements.lock -> $PI:portfolio_app/backend/requirements.lock"
else
  scp -q "${SSH_OPTS[@]}" backend/requirements.lock "$PI:portfolio_app/backend/requirements.lock" \
    || die "could not copy requirements.lock; nothing else was changed on the Pi"
fi
remote 'cd ~/portfolio_app/backend && .venv/bin/pip freeze > requirements.prev.txt.new && mv requirements.prev.txt.new requirements.prev.txt' \
  || die "could not save the current package versions; no packages were changed and no code was copied"
if ! remote 'cd ~/portfolio_app/backend && .venv/bin/pip install -q -r requirements.lock'; then
  {
    echo "ERROR: the package install failed. No code was copied: the Pi still runs the old code."
    echo "The venv may hold a mix of versions. Way back to the previous packages:"
    echo "$PREV_PKGS_WAY_BACK"
  } >&2
  exit 1
fi

echo "==> 5. Copy the code (never the venv / node_modules / data / git / .claude)"
# .claude/ is the laptop's Claude workspace: settings, skills and any worktree
# under .claude/worktrees/ (a whole second checkout). None of it belongs on
# prod. Excluded paths are also never deleted on the Pi, which is why
# requirements.prev.txt (written by step 4) is listed here.
if is_dry; then
  echo "  [dry-run] rsync -a --delete (excludes: .venv frontend/node_modules __pycache__ backend/data backend/static .git .claude backend/requirements.prev.txt) ./ $PI:portfolio_app/"
  echo "  [dry-run] rsync -a --delete frontend/dist/ $PI:portfolio_app/backend/static/"
else
  rsync -a --delete -e "ssh ${SSH_OPTS[*]}" \
    --exclude '.venv' --exclude 'frontend/node_modules' --exclude '__pycache__' \
    --exclude 'backend/data' --exclude 'backend/static' --exclude '.git' \
    --exclude '.claude' --exclude 'backend/requirements.prev.txt' \
    ./ "$PI:portfolio_app/"
  echo "==> 5b. Copy the built web files -> backend/static"
  rsync -a --delete -e "ssh ${SSH_OPTS[*]}" frontend/dist/ "$PI:portfolio_app/backend/static/"
fi

# Read-only notice: the unit file is installed by hand (deploy/README.md),
# so say when the one just copied differs from the installed one. It never
# installs anything and never fails the deploy.
echo "==> 5c. Service unit (read-only check)"
UNIT_CMP='cmp -s ~/portfolio_app/deploy/portfolio.service ~/.config/systemd/user/portfolio.service'
if is_dry; then
  echo "  [dry-run] ssh $PI: $UNIT_CMP   (when they differ: print how to install it; nothing is installed)"
elif remote "$UNIT_CMP"; then
  echo "  the installed unit matches deploy/portfolio.service"
else
  echo "  NOTE: the installed ~/.config/systemd/user/portfolio.service differs from deploy/portfolio.service"
  echo "        (or could not be compared). This deploy keeps the installed one. To install it, after this deploy:"
  echo "          scp deploy/portfolio.service $PI:~/.config/systemd/user/portfolio.service"
  echo "          ssh $PI 'systemctl --user daemon-reload && systemctl --user restart portfolio.service'"
  echo "        then test both addresses (deploy/README.md, \"The service unit\")."
fi

echo "==> 6. Restart and health check"

# health_check : 0 when the app answers, runs the version just written, and
# has not restarted by itself over a further 10 s. Prints why when it fails.
health_check() {
  local got n1 n2
  if is_dry; then
    health_wait
    echo "  [dry-run] ssh $PI: curl -fsS http://127.0.0.1:8000/api/status   (its version must equal '$VERSION_LINE')"
    echo "  [dry-run] ssh $PI: systemctl --user show portfolio.service -p NRestarts --value   (read twice, 10 s apart: must be equal)"
    return 0
  fi
  health_wait || { echo "  no answer from /api/health within 30 s"; return 1; }
  echo "  /api/health answers"
  got="$(ssh "${SSH_OPTS[@]}" "$PI" 'curl -fsS --max-time 10 --retry 5 --retry-connrefused --retry-delay 1 http://127.0.0.1:8000/api/status' | json_get version)" \
    || { echo "  could not read the version from /api/status"; return 1; }
  if [ "$got" != "$VERSION_LINE" ]; then
    echo "  /api/status reports version '$got', expected '$VERSION_LINE'"
    return 1
  fi
  echo "  version matches: $got"
  n1="$(ssh "${SSH_OPTS[@]}" "$PI" 'systemctl --user show portfolio.service -p NRestarts --value')" \
    || { echo "  could not read NRestarts"; return 1; }
  sleep 10
  n2="$(ssh "${SSH_OPTS[@]}" "$PI" 'systemctl --user show portfolio.service -p NRestarts --value')" \
    || { echo "  could not read NRestarts"; return 1; }
  if [ "$n1" != "$n2" ]; then
    echo "  the service restarted by itself (NRestarts $n1 -> $n2)"
    return 1
  fi
  echo "  no restarts over 10 s (NRestarts=$n2)"
}

restart_and_check() {
  remote 'systemctl --user restart portfolio.service' || { echo "  the restart command failed"; return 1; }
  health_check
}

if ! restart_and_check; then
  {
    echo
    echo "ERROR: the health check failed. Last 30 log lines from the Pi:"
    ssh "${SSH_OPTS[@]}" "$PI" 'journalctl --user -u portfolio.service -n 30 --no-pager' || echo "  (could not read the journal)"
    echo
    if [ -n "$NEW_MIGRATIONS" ]; then
      echo "Way back. This deploy brought a new migration ($NEW_MIGRATIONS), and the old code cannot"
      echo "open a migrated database. In this order:"
      echo "  1. the old code (and its packages):"
      echo "       git switch --detach ${PREV_COMMIT:-<the previous commit>} && ALLOW_UNMERGED=1 SKIP_BUSY_CHECK=1 PI=$PI ./deploy/deploy-to-pi.sh"
      echo "     Its health check will FAIL: that is expected. Go on."
      echo "  2. the snapshot THIS deploy took (not the one step 1 takes):"
      echo "       CONFIRM=yes PI=$PI ./deploy/restore-on-pi.sh $SNAPSHOT"
      echo "  3. git switch $DEFAULT_BRANCH"
      echo "  (what was written after that snapshot is lost)"
    elif [ -n "$GONE_MIGRATIONS" ]; then
      echo "This deploy went back across a migration ($GONE_MIGRATIONS): while the database is still"
      echo "migrated, this failure is expected. Now restore the snapshot taken by the deploy that"
      echo "brought the migration (NOT $SNAPSHOT, which this run took):"
      echo "       CONFIRM=yes PI=$PI ./deploy/restore-on-pi.sh <that predeploy-*.db>"
    else
      echo "Ways back:"
      echo "$PREV_PKGS_WAY_BACK"
      echo "$DB_WAY_BACK"
      echo "  (the code on the Pi is the new one; to put the old code back, check out the previous commit and deploy again)"
      if [ -n "$PREV_COMMIT" ] && [ "$PREV_COMMIT" = "${VERSION_LINE%% *}" ]; then
        echo "  This commit was already on the Pi: if an earlier deploy of it failed, that run's"
        echo "  snapshot and ways back are the ones to use, not these."
      fi
    fi
  } >&2
  exit 1
fi

if is_dry; then
  echo "==> DRY_RUN done: nothing was sent to the Pi."
else
  echo "==> Done ($VERSION_LINE) -> $PORTFOLIO_URL"
fi
