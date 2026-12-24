#!/usr/bin/env bash
# Makes the PNG icons from frontend/public/favicon.svg. Run it after changing
# that file, and commit the result. Needs rsvg-convert (librsvg).
set -euo pipefail
cd "$(dirname "$0")/../frontend/public"

rsvg-convert -w 192 -h 192 favicon.svg -o icon-192.png
rsvg-convert -w 512 -h 512 favicon.svg -o icon-512.png

# Phones cut their own shape out of the icon, so these fill the whole square
# and keep the drawing inside the middle 80%.
square="$(mktemp --suffix=.svg)"
trap 'rm -f "$square"' EXIT
sed -e 's|<rect [^>]*/>|<rect width="64" height="64" fill="#0d0d0d"/><g transform="translate(6.4 6.4) scale(0.8)">|' \
    -e 's|</svg>|</g></svg>|' favicon.svg > "$square"
rsvg-convert -w 512 -h 512 "$square" -o icon-maskable-512.png
rsvg-convert -w 180 -h 180 "$square" -o apple-touch-icon.png
