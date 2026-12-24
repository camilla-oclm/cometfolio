#!/usr/bin/env bash
# Tries the built release on a clean system, start to finish, in a throwaway
# Podman container with systemd:
#
#   packaging/build-release.sh && packaging/test-install.sh IMAGE
#
# IMAGE needs systemd as its command, curl, tar, gzip and a user called "tester".
# Inside: install, use, back up, restore, update, two updates that fail, a
# damaged download, uninstall, install again while answering its questions,
# connect Claude (a stand-in, nothing is called), delete everything.
set -euo pipefail

if [ "${1:-}" != --inside ]; then
  cd "$(dirname "$0")/.."
  IMAGE="${1:?which image?}"
  NAME="cometfolio-test-$$"
  trap 'podman rm -f -t 0 "$NAME" > /dev/null 2>&1 || true' EXIT
  podman run -d --name "$NAME" --systemd=always -v "$PWD/dist:/dist:ro,z" \
    -v "$PWD/packaging:/packaging:ro,z" "$IMAGE" > /dev/null
  podman exec "$NAME" sh -c 'for i in $(seq 60); do s=$(systemctl is-system-running 2>/dev/null); case "$s" in running|degraded) exit 0;; esac; sleep 0.5; done; exit 1' \
    || { echo "systemd did not start in $IMAGE" >&2; exit 1; }
  podman exec "$NAME" loginctl enable-linger tester
  podman exec "$NAME" sh -c 'for i in $(seq 60); do [ -S /run/user/$(id -u tester)/bus ] && exit 0; sleep 0.5; done; exit 1'
  podman exec -u tester -w /home/tester "$NAME" sh -c \
    'export HOME=/home/tester USER=tester XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; exec bash /packaging/test-install.sh --inside'
  exit
fi

# ---------- inside the container ----------

CF="$HOME/.local/bin/cometfolio"
DATA="$HOME/.local/share/cometfolio"
LIB="$HOME/.local/lib/cometfolio"
LOG="$HOME/test.log"
export PATH="$PATH:$HOME/.local/bin"

ok()   { printf '  ok    %s\n' "$*"; }
fail() { printf '  FAIL  %s\n' "$*"; tail -n 40 "$LOG"; exit 1; }
check() { local what="$1"; shift; if "$@" > /dev/null 2>&1; then ok "$what"; else fail "$what"; fi; }
version() { curl -fsS "$URL/api/status" | sed 's/.*"version":"\([^ "]*\).*/\1/'; }
url() { URL="http://127.0.0.1:$(sed -n 's/^PORTFOLIO_PORT=//p' "$HOME/.config/cometfolio/cometfolio.env")"; }
trades() { curl -fsS "$URL/api/portfolio/transactions" | grep -o '"ticker":"[A-Z]*"' | sort | tr '\n' ' '; }
add_trade() {
  curl -fsS -X POST -H 'Content-Type: application/json' "$URL/api/portfolio/transactions" \
    -d "{\"ticker\":\"$1\",\"type\":\"BUY\",\"quantity\":2,\"price\":100,\"date\":\"2025-06-02\"}" > /dev/null
}
# answering TEXT COMMAND... : runs it in a terminal of its own and types TEXT.
answering() {
  "$HOME/typist/bin/python" - "$@" <<'EOF'
import os, pty, sys, time
text, command = sys.argv[1], sys.argv[2:]
pid, fd = pty.fork()
if pid == 0:
    os.execvp(command[0], command)
answers = [line + "\n" for line in text.split("|")]
seen = b""
while True:
    try:
        chunk = os.read(fd, 4096)
    except OSError:
        break
    if not chunk:
        break
    sys.stdout.buffer.write(chunk)
    seen += chunk
    if answers and (seen.rstrip().endswith(b"[y/N]") or seen.rstrip().endswith(b"to go on:")):
        os.write(fd, answers.pop(0).encode())
        seen = b""
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
EOF
}
# variant VERSION SCRIPT : a release like the built one, with that version,
# changed by a shell script that runs in its folder.
variant() {
  local dir="$HOME/variant-$1"
  mkdir -p "$dir" && tar -xzf /dist/cometfolio.tar.gz -C "$dir"
  (cd "$dir/cometfolio" && printf '%s 2026-01-01T00:00:00Z\n' "$1" > VERSION && eval "$2")
  tar -C "$dir" -czf "$dir/cometfolio.tar.gz" cometfolio
  (cd "$dir" && sha256sum cometfolio.tar.gz > cometfolio.tar.gz.sha256)
  VARIANT="$dir/cometfolio.tar.gz"
}

# shellcheck disable=SC1091
. /etc/os-release
echo "== $PRETTY_NAME"

SECONDS=0
bash /dist/install.sh --yes --no-open > "$LOG" 2>&1 || fail "install"
ok "install (${SECONDS} s)"
url
BUILT="$(tar -xzOf /dist/cometfolio.tar.gz cometfolio/VERSION | cut -d' ' -f1)"
check "the right version answers" [ "$(version)" = "$BUILT" ]
check "the web page is served" sh -c "curl -fsS $URL/ | grep -q '<title>Cometfolio</title>'"
check "another host name is refused" sh -c "[ \$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: evil.example' $URL/api/health) = 400 ]"
check "only this computer can reach it" sh -c "! grep -q ' 00000000:$(printf '%04X' "${URL##*:}") ' /proc/net/tcp"
check "the data folder is private" [ "$(stat -c %a "$DATA")$(stat -c %a "$DATA/portfolio.db")" = 700600 ]
check "the settings file is private" [ "$(stat -c %a "$HOME/.config/cometfolio/cometfolio.env")" = 600 ]
check "menu entry and icon" test -f "$HOME/.local/share/applications/cometfolio.desktop" -a -f "$HOME/.local/share/icons/hicolor/scalable/apps/cometfolio.svg"
check "it starts at login" systemctl --user is-enabled cometfolio
check "status" sh -c "$CF status | grep -q ': running'"
check "claude, not installed" sh -c "$CF claude < /dev/null | grep -q 'is not installed'"

add_trade AAAA || fail "add a trade"
"$CF" backup > "$LOG" 2>&1 || fail "backup"
SAVED="$(basename "$DATA"/backups/manual-*.db)"
add_trade BBBB
"$CF" restore "$SAVED" > "$LOG" 2>&1 || fail "restore"
check "backup and restore" [ "$(trades)" = '"ticker":"AAAA" ' ]

variant 9.1.0 "true"
SECONDS=0
"$CF" update --from "$VARIANT" > "$LOG" 2>&1 || fail "update"
ok "update (${SECONDS} s)"
check "the new version answers, with the data" [ "$(version) $(trades)" = '9.1.0 "ticker":"AAAA" ' ]

variant 9.2.0 'echo "raise RuntimeError(\"broken on purpose\")" >> app/main.py'
if "$CF" update --from "$VARIANT" > "$LOG" 2>&1; then fail "a broken update must report a failure"; fi
check "a broken update is undone" [ "$(version) $(trades)" = '9.1.0 "ticker":"AAAA" ' ]

# This one changes the database first and then breaks: the data must go back too.
HEAD="$(find "$LIB/current/alembic/versions" -name '0*.py' -printf '%f\n' | sort | tail -n 1 | cut -d_ -f1)"
variant 9.3.0 "cat > alembic/versions/9999_break.py <<'EOF'
from alembic import op
revision = '9999'
down_revision = '$HEAD'
def upgrade():
    op.execute(\"DELETE FROM transactions\")
EOF
sed -i 's/^    init_db()\$/    init_db(); raise RuntimeError(\"broken after the upgrade\")/' app/main.py
grep -q 'broken after' app/main.py"
if "$CF" update --from "$VARIANT" > "$LOG" 2>&1; then fail "a broken upgrade must report a failure"; fi
check "a broken database upgrade is undone" [ "$(version) $(trades)" = '9.1.0 "ticker":"AAAA" ' ]
check "the copy from before it was kept" sh -c "ls $DATA/backups | grep -q '^preupdate-'"

cp "$VARIANT" "$HOME/damaged.tar.gz"; echo x >> "$HOME/damaged.tar.gz"; cp "$VARIANT.sha256" "$HOME/damaged.tar.gz.sha256"
if "$CF" update --from "$HOME/damaged.tar.gz" > "$LOG" 2>&1; then fail "a damaged file must be refused"; fi
check "a damaged file is refused" grep -q "does not match its checksum" "$LOG"
check "at most two versions are kept" [ "$(find "$LIB/versions" -mindepth 1 -maxdepth 1 | wc -l)" -le 2 ]

# The typist outlives the uninstall: a Python of its own.
cp -R "$(dirname "$(dirname "$(readlink -f "$LIB/current/.venv/bin/python")")")" "$HOME/typist"
ln -sf "$(basename "$(readlink -f "$LIB/current/.venv/bin/python")")" "$HOME/typist/bin/python"

"$CF" uninstall > "$LOG" 2>&1 || fail "uninstall"
LEFT="$(find "$HOME/.local/lib" "$HOME/.local/bin" "$HOME/.config" "$HOME/.local/share" -iname '*cometfolio*' ! -path "$DATA*" 2>/dev/null || true)"
check "uninstall leaves nothing but the data" [ -z "$LEFT" ]
check "the data is still there" test -s "$DATA/portfolio.db"

mkdir -p "$HOME/standin"
cat > "$HOME/standin/claude" <<'EOF'
#!/bin/sh
case "$*" in
  --version) echo "2.0.0 (Claude Code)" ;;
  "auth status") echo '{"loggedIn": true, "subscriptionType": "pro", "authMethod": "claude.ai"}' ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$HOME/standin/claude"
# This time as the README says it: curl | bash, from a download address.
PYTHON="$HOME/typist/bin/python" DIST=/dist bash /packaging/serve-release.sh 8099 > "$HOME/server.log" 2>&1 &
SERVER=$!
for _ in $(seq 40); do curl -fsS http://127.0.0.1:8099/install.sh > /dev/null 2>&1 && break; sleep 0.25; done
PATH="$HOME/standin:$PATH" answering "y|y" bash -c \
  'curl -fsSL http://127.0.0.1:8099/install.sh | bash -s -- --no-open --port 9123' > "$LOG" 2>&1 || true
kill "$SERVER"
check "it was downloaded" grep -q "Downloading the latest release" "$LOG"
if curl -fsS http://127.0.0.1:9123/api/health > /dev/null 2>&1; then
  url; check "installed again, it finds the data" [ "$(trades)" = '"ticker":"AAAA" ' ]
else fail "install again"; fi
check "it asked about Claude and said what may change" grep -q "may change or be removed" "$LOG"
check "the AI features are on after two yeses" sh -c "curl -fsS $URL/api/settings | grep -q '\"llm_enabled\":true'"

if "$CF" uninstall --delete-data < /dev/null > "$LOG" 2>&1; then fail "deleting the data must ask first"; fi
check "without a confirmation nothing is deleted" test -s "$DATA/portfolio.db"
answering "delete" "$CF" uninstall --delete-data > "$LOG" 2>&1 || fail "delete everything"
check "after 'delete' everything is gone" [ ! -e "$DATA" -a ! -e "$LIB" -a ! -e "$CF" ]
echo "== passed"
