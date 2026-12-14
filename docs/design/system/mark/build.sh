#!/usr/bin/env bash
# Build the favicon set from the chosen mark (B: front card solid).
#
#   bash docs/design/system/mark/build.sh
#
# Writes mark/out/: favicon.svg, favicon-32.png, favicon.ico, apple-touch-icon.png (180).
# These replace the files of the same names in mtg_collector/static/. The shipped SVG carries
# literal colours: a favicon has no page around it to supply --accent.
# Rasterises with macOS sips, which reads SVG.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$HERE/out"
mkdir -p "$OUT"

ACCENT="#8b7cff"   # --accent, dark theme
BG="#0f1012"       # --bg, dark theme

# The mark with its accent resolved.
sed "s/var(--accent, $ACCENT)/$ACCENT/g" "$HERE/mark-b.svg" > "$OUT/favicon.svg"
# The home-screen icon: the mark on the dark background (iOS rounds the corners itself). It cuts the
# gap with a background-coloured stroke, not a mask: sips renders mask edges soft at 180px.
cp "$HERE/app-b.svg" "$OUT/apple-touch-icon.svg"

sips -s format png -z 32 32 "$OUT/favicon.svg" --out "$OUT/favicon-32.png" >/dev/null
sips -s format png -z 180 180 "$OUT/apple-touch-icon.svg" --out "$OUT/apple-touch-icon.png" >/dev/null

# favicon.ico: one 32×32 PNG-in-ICO entry, the same shape as the site's current one.
python3 - "$OUT/favicon-32.png" "$OUT/favicon.ico" <<'PY'
import struct, sys
png = open(sys.argv[1], "rb").read()
header = struct.pack("<HHH", 0, 1, 1)
entry = struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(png), 6 + 16)
open(sys.argv[2], "wb").write(header + entry + png)
PY

rm "$OUT/apple-touch-icon.svg"
ls -la "$OUT"
