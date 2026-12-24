#!/usr/bin/env bash
# Installs or updates Cometfolio for the current user. No root, nothing outside
# your home folder:
#
#   ~/.local/lib/cometfolio/          the program: each version in its own folder
#   ~/.local/share/cometfolio/        your data (an update or an uninstall leaves it alone)
#   ~/.config/cometfolio/             the address and folders it uses
#   ~/.local/bin/cometfolio           the command
#   an app menu entry, its icon, and a background service (systemd, user)
#
#   install.sh [--from FILE] [--port N] [--no-open] [--yes]
#
#   --from FILE   install this cometfolio.tar.gz (its .sha256 must sit beside it)
#                 instead of downloading the latest release
#   --port N      the local port (default: the first free one from 8642)
#   --no-open     do not open the app at the end
#   --yes         ask nothing: take the default answer to every question
#
# An update that does not start is undone: the version and the data from before
# it are put back.
set -euo pipefail

REPO="camilla-oclm/cometfolio"
DOWNLOAD="https://github.com/$REPO/releases/latest/download"
PROTOCOL="=https"   # nothing is fetched over plain http
UV_VERSION="0.13.12"
PYTHON_VERSION="3.13"
FIRST_PORT=8642
NEEDED_MB=1200
KEEP_UPDATE_BACKUPS=3

LIB="$HOME/.local/lib/cometfolio"
BIN="$HOME/.local/bin/cometfolio"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/cometfolio"
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/cometfolio"
ENV_FILE="$CONFIG/cometfolio.env"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="cometfolio.service"

FROM="" PORT="" OPEN=1 YES=0 STAGE2="" PHONE_OFF=0
TMP="" STEP="starting" TOLD=0

say()  { printf '%s\n' "$*"; }
step() { STEP="$*"; printf '\n==> %s\n' "$*"; }
die()  { TOLD=1; printf '\nCometfolio: %s\n' "$*" >&2; exit 1; }

cleanup() {
  local code=$?
  [ -z "$TMP" ] || rm -rf "$TMP"
  if [ "$code" -ne 0 ] && [ "$TOLD" -eq 0 ]; then
    printf '\nCometfolio: the installation stopped while: %s\n' "$STEP" >&2
  fi
}

# ask QUESTION : true for yes. Works under "curl ... | bash" too, where stdin
# is the script itself; without a terminal, and with --yes, the answer is no.
ask() {
  local answer=""
  if [ "$YES" -eq 1 ] || ! { : < /dev/tty; } 2>/dev/null; then return 1; fi
  printf '\n%s [y/N] ' "$1" > /dev/tty
  read -r answer < /dev/tty || true
  [[ "$answer" =~ ^[Yy] ]]
}

setting() { sed -n "s/^$1=\"\{0,1\}\([^\"]*\)\"\{0,1\}\$/\1/p" "$ENV_FILE" 2>/dev/null | head -n 1; }

# ---------- before anything is written ----------

check_system() {
  step "Checking this computer"
  [ "$(uname -s)" = Linux ] || die "this installer is for Linux."
  case "$(uname -m)" in
    x86_64|aarch64) ;;
    *) die "there are no packages for this processor ($(uname -m)); it needs x86-64 or 64-bit ARM." ;;
  esac
  [ "$(id -u)" -ne 0 ] || die "run this as your own user, not as root (no sudo): it installs into your home folder."
  # These end up in a service file and a menu entry, which have quoting rules of their own.
  local p
  for p in "$HOME" "$DATA" "$CONFIG"; do
    [[ "$p" =~ ^/[A-Za-z0-9/._@+-]+$ ]] || die "the folder name '$p' has a space or a special character, which is not supported."
  done
  local tool missing=()
  for tool in curl tar gzip sha256sum flock; do
    command -v "$tool" > /dev/null || missing+=("$tool")
  done
  [ "${#missing[@]}" -eq 0 ] || die "please install first: ${missing[*]}"
  if ! systemctl --user show-environment > /dev/null 2>&1; then
    die "it needs systemd's user services, which do not answer here. Log in to a normal desktop or SSH session and try again."
  fi
  local free
  free="$(df -Pm "$HOME" | awk 'NR == 2 { print $4 }')"
  [ "$free" -ge "$NEEDED_MB" ] || die "it needs about $NEEDED_MB MB free in your home folder; there are $free MB."
  say "    Linux $(uname -m), systemd, $((free / 1024)) GB free"
}

# ---------- the release ----------

fetch_release() {
  local here=""
  if [ -z "$FROM" ] && [ -f "${BASH_SOURCE[0]:-}" ]; then
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cometfolio.tar.gz"
    if [ -f "$here" ]; then FROM="$here"; fi
  fi
  if [ -n "$FROM" ]; then
    step "Reading $FROM"
    [ -f "$FROM" ] || die "there is no file $FROM"
    [ -f "$FROM.sha256" ] || die "its checksum file is missing: $FROM.sha256"
    cp "$FROM" "$TMP/cometfolio.tar.gz"
    cp "$FROM.sha256" "$TMP/cometfolio.tar.gz.sha256"
  else
    step "Downloading the latest release"
    { curl -fL --proto "$PROTOCOL" --retry 3 --progress-bar -o "$TMP/cometfolio.tar.gz" "$DOWNLOAD/cometfolio.tar.gz" \
      && curl -fsSL --proto "$PROTOCOL" --retry 3 -o "$TMP/cometfolio.tar.gz.sha256" "$DOWNLOAD/cometfolio.tar.gz.sha256"
    } || die "could not download it from github.com/$REPO. Is there a published release, and are you online?"
  fi
  local want got
  want="$(cut -d' ' -f1 "$TMP/cometfolio.tar.gz.sha256")"
  got="$(sha256sum "$TMP/cometfolio.tar.gz" | cut -d' ' -f1)"
  [ "$want" = "$got" ] || die "the file does not match its checksum, so nothing was installed. Get it again."
  mkdir "$TMP/release"
  tar -xzf "$TMP/cometfolio.tar.gz" -C "$TMP/release" --no-same-owner
  [ -f "$TMP/release/cometfolio/VERSION" ] || die "this is not a Cometfolio release."
  # Kept apart from the version number: a rebuilt 1.2.3 is a different program.
  printf '%s\n' "${got:0:8}" > "$TMP/release/cometfolio/BUILD"
  say "    version $(cut -d' ' -f1 "$TMP/release/cometfolio/VERSION"), checksum correct"
}

# ---------- the program ----------

# Sets UV to a uv that works: this computer's own when it is recent enough,
# else a private copy that touches nothing else.
UV=""
find_uv() {
  local found major minor
  found="$(command -v uv || true)"
  if [ -n "$found" ]; then
    IFS=. read -r major minor _ < <("$found" --version 2>/dev/null | cut -d' ' -f2)
    if [ "${major:-0}" -gt 0 ] || [ "${minor:-0}" -ge 9 ]; then UV="$found"; return; fi
  fi
  UV="$LIB/tools/uv"
  if [ -x "$UV" ] && [ "$("$UV" --version 2>/dev/null | cut -d' ' -f2)" = "$UV_VERSION" ]; then return; fi
  say "    getting uv $UV_VERSION, which installs Python and the packages"
  curl -fsSL --proto '=https' --retry 3 -o "$TMP/uv-install.sh" "https://astral.sh/uv/$UV_VERSION/install.sh" \
    || die "could not download uv from astral.sh."
  UV_UNMANAGED_INSTALL="$LIB/tools" sh "$TMP/uv-install.sh" > "$TMP/uv.log" 2>&1 \
    || { cat "$TMP/uv.log" >&2; die "could not install uv."; }
}

run_uv() {
  # Only our own settings: a uv.toml or an index of the user's must not change
  # what is installed. The checksums in requirements.lock would refuse it anyway.
  # The cache sits beside the versions, so they share their files on disk and an
  # uninstall leaves nothing behind.
  env -u VIRTUAL_ENV -u PYTHONPATH -u PYTHONHOME -u UV_INDEX_URL -u UV_DEFAULT_INDEX -u UV_EXTRA_INDEX_URL \
    UV_NO_CONFIG=1 UV_PYTHON_INSTALL_DIR="$LIB/python" UV_CACHE_DIR="$LIB/tools/cache" "$UV" "$@"
}

install_program() {
  local release="$1"
  mkdir -p "$LIB/versions"
  if [ -f "$TARGET/.complete" ]; then
    say "    this build is already here"
    return
  fi
  step "Installing Python and the packages (a few minutes on a slow line)"
  rm -rf "$TARGET"   # a half-finished try of this same build
  cp -R "$release" "$TARGET"
  find_uv
  run_uv venv --quiet --managed-python --python "$PYTHON_VERSION" "$TARGET/.venv"
  run_uv pip install --quiet --python "$TARGET/.venv/bin/python" --require-hashes --only-binary :all: \
    --compile-bytecode -r "$TARGET/requirements.lock"
  run_uv cache prune --quiet || true
  touch "$TARGET/.complete"
  say "    done"
}

# ---------- settings, service, menu ----------

port_free() { ! (exec 3<> "/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

write_settings() {
  mkdir -p "$CONFIG"
  if [ -f "$ENV_FILE" ]; then
    if [ -n "$PORT" ] && [ "$PORT" != "$(setting PORTFOLIO_PORT)" ] && [ -n "$(setting PORTFOLIO_PHONE_USER)" ]; then
      # The phone's address holds the old port, which another program may take next.
      "$BIN" phone off || die "the port was not changed, because the phone still uses the old one."
      PHONE_OFF=1
    fi
    if [ -n "$PORT" ]; then sed -i "s/^PORTFOLIO_PORT=.*/PORTFOLIO_PORT=$PORT/" "$ENV_FILE"; fi
    PORT="$(setting PORTFOLIO_PORT)"
    DATA="$(setting PORTFOLIO_DATA_DIR)"
    [ -n "$PORT" ] && [ -n "$DATA" ] || die "$ENV_FILE is damaged: it needs PORTFOLIO_PORT and PORTFOLIO_DATA_DIR."
    return
  fi
  if [ -n "$PORT" ]; then
    port_free "$PORT" || die "port $PORT is already in use."
  else
    PORT=$FIRST_PORT
    while ! port_free "$PORT"; do
      PORT=$((PORT + 1))
      [ "$PORT" -lt $((FIRST_PORT + 50)) ] || die "no free port found; choose one with --port."
    done
  fi
  # PATH is saved because a service starts with a shorter one than your
  # terminal has, and could then not find Claude Code.
  local path="${PATH//[\"\\\`\$]/}"
  (umask 077; cat > "$ENV_FILE" <<EOF
# Cometfolio's settings. After a change: cometfolio restart
PORTFOLIO_PORT=$PORT
PORTFOLIO_DATA_DIR=$DATA
PATH="$path"
EOF
  )
}

fill_in() { sed -e "s|@LIB@|$LIB|g" -e "s|@BIN@|$BIN|g" -e "s|@ENV_FILE@|$ENV_FILE|g" "$1"; }

install_desktop() {
  local from="$TARGET/share" icons="$SHARE/icons/hicolor"
  mkdir -p "$UNITS" "$SHARE/applications" "$(dirname "$BIN")" \
    "$icons/scalable/apps" "$icons/512x512/apps" "$icons/192x192/apps"
  fill_in "$from/cometfolio.service.in" > "$UNITS/$UNIT"
  fill_in "$from/cometfolio.desktop.in" > "$SHARE/applications/cometfolio.desktop"
  install -m 644 "$from/cometfolio.svg" "$icons/scalable/apps/cometfolio.svg"
  install -m 644 "$from/cometfolio-512.png" "$icons/512x512/apps/cometfolio.png"
  install -m 644 "$from/cometfolio-192.png" "$icons/192x192/apps/cometfolio.png"
  ln -sfn "$LIB/current/bin/cometfolio" "$BIN"
  # Desktops notice new entries by themselves; these only make it quicker.
  update-desktop-database "$SHARE/applications" > /dev/null 2>&1 || true
  if [ -f "$icons/index.theme" ]; then gtk-update-icon-cache -q "$icons" > /dev/null 2>&1 || true; fi
  systemctl --user daemon-reload
}

switch_to() { ln -sfn "$1" "$LIB/current.new" && mv -T "$LIB/current.new" "$LIB/current"; }

# starts VERSION_LINE : true when the app answers with this version in time.
starts() {
  local i got restarts
  systemctl --user reset-failed "$UNIT" 2>/dev/null || true
  systemctl --user restart "$UNIT" || return 1
  for ((i = 0; i < 90; i++)); do
    if got="$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/api/status" 2>/dev/null)"; then
      case "$got" in *"\"version\":\"$1\""*) return 0 ;; esac
    fi
    if systemctl --user is-failed --quiet "$UNIT"; then return 1; fi
    # Crashed and started again twice already: it will not get better.
    restarts="$(systemctl --user show "$UNIT" -p NRestarts --value 2>/dev/null || true)"
    if [ "${restarts:-0}" -ge 2 ]; then return 1; fi
    sleep 1
  done
  return 1
}

busy() {
  local got
  got="$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/api/status" 2>/dev/null)" || return 1
  case "$got" in *'"llm_busy":null'*) return 1 ;; esac
  return 0
}

last_lines() {
  say "" >&2
  say "The last lines of its log:" >&2
  journalctl --user -u "$UNIT" -n 25 --no-pager -o cat 2>/dev/null | sed 's/^/    /' >&2 || true
}

# ---------- putting it together ----------

go_live() {
  local version previous="" previous_version="" saved="" failed
  version="$(cat "$TARGET/VERSION")"
  if [ -L "$LIB/current" ]; then previous="$(readlink -f "$LIB/current" || true)"; fi
  if [ -n "$previous" ] && [ -f "$previous/.complete" ] && [ "$previous" != "$TARGET" ]; then
    previous_version="$(cat "$previous/VERSION")"
    if busy; then
      die "an AI task is running in the app, and an update would cut it short. Try again when it has finished."
    fi
    step "Updating ${previous_version%% *} to ${version%% *}"
    systemctl --user stop "$UNIT" 2>/dev/null || true
    if [ -f "$DATA/portfolio.db" ]; then
      mkdir -p "$DATA/backups" && chmod 700 "$DATA/backups"
      saved="preupdate-$(date +%Y%m%d-%H%M%S).db"
      if ! "$TARGET/.venv/bin/python" "$TARGET/share/snapshot.py" "$DATA/portfolio.db" "$DATA/backups/$saved"; then
        systemctl --user start "$UNIT" || true
        die "your data could not be backed up, so nothing was updated. The app runs as before."
      fi
      say "    your data is backed up as $saved"
    fi
  else
    previous=""
    step "Starting it"
  fi

  switch_to "$TARGET"
  install_desktop
  systemctl --user enable --quiet "$UNIT"
  if starts "$version"; then
    say "    it answers at http://127.0.0.1:$PORT"
    prune "$previous"
    return
  fi

  last_lines
  systemctl --user stop "$UNIT" 2>/dev/null || true
  if [ -z "$previous" ]; then
    systemctl --user disable --quiet "$UNIT" 2>/dev/null || true
    die "it was installed but does not start (see above). To remove it: $BIN uninstall"
  fi

  step "The new version does not start: putting ${previous_version%% *} back"
  if [ -n "$saved" ]; then
    "$TARGET/.venv/bin/python" "$TARGET/share/restore_db.py" --data-dir "$DATA" "$saved" \
      || die "your data could not be put back by itself. It is safe in $DATA/backups/$saved"
  fi
  failed="$TARGET"
  TARGET="$previous"
  switch_to "$previous"
  install_desktop
  if starts "$previous_version"; then
    rm -rf "$failed"
    die "the update failed and was undone: ${previous_version%% *} runs again, with your data as it was."
  fi
  last_lines
  die "the update failed, and the version from before does not start either. Your data is safe in $DATA/backups/$saved"
}

# Keeps the running version and the one before it, and the copies of the data
# from the last updates. Only called once the new version runs. The date in a
# name is what counts, and a copy with a name of the user's own is left alone.
prune() {
  local dir old
  for dir in "$LIB"/versions/*/; do
    dir="${dir%/}"
    if [ "$dir" != "$TARGET" ] && [ "$dir" != "$1" ]; then rm -rf "$dir"; fi
  done
  while IFS= read -r old; do
    rm -f "$DATA/backups/$old"
  done < <(find "$DATA/backups" -maxdepth 1 -type f -printf '%f\n' 2>/dev/null \
    | grep -E '^preupdate-[0-9]{8}-[0-9]{6}\.db$' | sort | head -n "-$KEEP_UPDATE_BACKUPS")
}

finish() {
  local version
  version="$(cut -d' ' -f1 "$TARGET/VERSION")"
  say ""
  say "Cometfolio $version is installed and running."
  say ""
  say "  Open it     from your app menu, or run: cometfolio"
  say "  Your data   $DATA (only on this computer)"
  say "  Commands    cometfolio help"
  if [ "$PHONE_OFF" -eq 1 ]; then
    say ""
    say "  The port changed, so your phone needs the new address: cometfolio phone"
  fi
  case ":$PATH:" in
    *":$(dirname "$BIN"):"*) ;;
    *) say ""
       say "  Your terminal does not look in $(dirname "$BIN") yet. Until you add it to PATH, type:"
       say "  $BIN" ;;
  esac
}

stage2() {
  local release="$1" fresh=1 build
  mkdir -p "$LIB"
  exec 9> "$LIB/.lock"
  flock -n 9 || die "another installation is running."
  build="$(cut -d' ' -f1 "$release/VERSION")-$(cat "$release/BUILD")"
  TARGET="$LIB/versions/$build"
  if [ -L "$LIB/current" ]; then fresh=0; fi
  write_settings
  if [ "$fresh" -eq 1 ] && [ -s "$DATA/portfolio.db" ]; then
    say ""
    say "    Found data from an earlier installation in $DATA; it will be used."
  fi
  install_program "$release"
  go_live
  exec 9>&-
  finish
  if [ "$fresh" -eq 1 ] && ask "Do you want to use the AI features with your own Claude plan? (You can do this later.)"; then
    "$BIN" claude < /dev/tty || true
  fi
  if [ "$fresh" -eq 1 ] && ask "Do you want to open it on your phone too? It goes through Tailscale, a private network between your own devices. (You can do this later.)"; then
    "$BIN" phone < /dev/tty || true
  fi
  if [ "$OPEN" -eq 1 ] && [ "$fresh" -eq 1 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then "$BIN" open || true; fi
}

main() {
  local again=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --from)    [ $# -ge 2 ] || die "--from needs a file"; FROM="$2"; shift 2 ;;
      --port)    [ $# -ge 2 ] || die "--port needs a number"; PORT="$2"; again+=(--port "$2"); shift 2 ;;
      --no-open) OPEN=0; again+=("$1"); shift ;;
      --yes)     YES=1; again+=("$1"); shift ;;
      --release) [ $# -ge 2 ] || die "--release needs a folder"; STAGE2="$2"; shift 2 ;;  # used by this script itself
      -h|--help) say "install.sh [--from FILE] [--port N] [--no-open] [--yes]"; exit 0 ;;
      *) die "unknown option $1" ;;
    esac
  done
  if [ -n "$PORT" ]; then
    [[ "$PORT" =~ ^[0-9]{4,5}$ ]] && [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || die "--port takes a number from 1024 to 65535"
  fi
  TMP="$(mktemp -d)"
  trap cleanup EXIT
  if [ -n "$STAGE2" ]; then
    stage2 "$STAGE2"
    return
  fi
  say "Cometfolio: your investments, on your own machine"
  check_system
  fetch_release
  # The rest is done by the installer inside the release, so an update always
  # runs the steps written for the version it installs.
  bash "$TMP/release/cometfolio/install.sh" --release "$TMP/release/cometfolio" "${again[@]}" || { TOLD=1; exit 1; }
}

TARGET=""
main "$@"
