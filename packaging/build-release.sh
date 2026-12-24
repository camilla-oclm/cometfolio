#!/usr/bin/env bash
# Builds one installable release into dist/:
#
#   dist/cometfolio.tar.gz         the app, its built web pages and the installer
#   dist/cometfolio.tar.gz.sha256  its checksum, which the installer verifies
#   dist/install.sh                the installer on its own
#
# The names stay the same for every version, so "the latest release" always has
# the same address. The version is the one in backend/app/version.py.
# Needs Node 22.12 or newer. SKIP_NPM_CI=1 keeps the packages already there.
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' backend/app/version.py)"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.-]*)$ ]] || { echo "no usable version in backend/app/version.py" >&2; exit 1; }

echo "==> Web pages"
[ -n "${SKIP_NPM_CI:-}" ] || npm --prefix frontend ci --no-fund --no-audit
npm --prefix frontend run build

echo "==> Files"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
ROOT="$STAGE/cometfolio"
mkdir -p "$ROOT/bin" "$ROOT/share"
# Only what git knows: a stray local file never ends up in a release.
git ls-files -z backend/app backend/alembic backend/alembic.ini | while IFS= read -r -d '' f; do
  install -D -m 644 "$f" "$ROOT/${f#backend/}"
done
cp -R frontend/dist "$ROOT/static"
install -m 644 backend/requirements-runtime.lock "$ROOT/requirements.lock"
install -m 755 packaging/cometfolio "$ROOT/bin/cometfolio"
install -m 755 packaging/install.sh "$ROOT/install.sh"
install -m 644 packaging/snapshot.py packaging/phone.py deploy/restore_db.py "$ROOT/share/"
install -m 644 packaging/cometfolio.service.in packaging/cometfolio.desktop.in "$ROOT/share/"
install -m 644 frontend/public/favicon.svg "$ROOT/share/cometfolio.svg"
install -m 644 frontend/public/icon-512.png "$ROOT/share/cometfolio-512.png"
install -m 644 frontend/public/icon-192.png "$ROOT/share/cometfolio-192.png"
install -m 644 LICENSE docs/reference.html "$ROOT/share/"
WHEN="$(TZ=UTC git log -1 --format=%cd --date=format-local:%Y-%m-%dT%H:%M:%SZ)"
printf '%s %s\n' "$VERSION" "$WHEN" > "$ROOT/VERSION"

echo "==> Archive"
mkdir -p dist
tar -C "$STAGE" --sort=name --owner=0 --group=0 --numeric-owner --mtime="$WHEN" -cf - cometfolio | gzip -n -9 > dist/cometfolio.tar.gz
(cd dist && sha256sum cometfolio.tar.gz > cometfolio.tar.gz.sha256)
install -m 755 packaging/install.sh dist/install.sh
echo "Cometfolio $VERSION: dist/cometfolio.tar.gz ($(du -h dist/cometfolio.tar.gz | cut -f1))"
