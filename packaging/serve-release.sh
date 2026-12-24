#!/usr/bin/env bash
# Offers the built release for download on this computer only, to try the
# README's one-line installation before anything is published:
#
#   packaging/build-release.sh && packaging/serve-release.sh [PORT]
#
# The installer it hands out is the real one, except that it downloads from here
# instead of GitHub. Stop it with Ctrl+C.
set -euo pipefail

PORT="${1:-8099}"
DIST="${DIST:-$(cd "$(dirname "$0")/.." && pwd)/dist}"
PYTHON="${PYTHON:-python3}"
ADDRESS="http://127.0.0.1:$PORT"

FOLDER="$(mktemp -d)"
trap 'rm -rf "$FOLDER"' EXIT
cp "$DIST/cometfolio.tar.gz" "$DIST/cometfolio.tar.gz.sha256" "$FOLDER/"
sed -e "s|^DOWNLOAD=.*|DOWNLOAD=\"$ADDRESS\"|" -e 's|^PROTOCOL=.*|PROTOCOL="=http"|' "$DIST/install.sh" > "$FOLDER/install.sh"
grep -q "^DOWNLOAD=\"$ADDRESS\"" "$FOLDER/install.sh" && grep -q '^PROTOCOL="=http"' "$FOLDER/install.sh" \
  || { echo "the installer has changed: this script no longer fits it" >&2; exit 1; }

echo "curl -fsSL $ADDRESS/install.sh | bash"
"$PYTHON" -m http.server "$PORT" --bind 127.0.0.1 --directory "$FOLDER" &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null; rm -rf "$FOLDER"' EXIT
trap 'exit 0' INT TERM
wait "$SERVER"
