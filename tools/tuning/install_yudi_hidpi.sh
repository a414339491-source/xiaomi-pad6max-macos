#!/usr/bin/env bash
# Install Apple-native 5-tier 120 Hz Retina HiDPI scaling override for Xiaomi Pad 6 Max 14 (yudi)
# 14.0" 2880x1800 @ 120 Hz Dual-DSI CSOT NT36532E (DisplayVendorID=0x610, DisplayProductID=0xa00e).
#
# 16:10 2x ladder matching the 2880x1800 panel:
#   - 1024x640  @ 2.0x HiDPI (2048x1280 px) — Larger Text
#   - 1280x800  @ 2.0x HiDPI (2560x1600 px) — Medium-Large
#   - 1440x900  @ 2.0x HiDPI (2880x1800 px) — Default (1:1 Native Retina)
#   - 1680x1050 @ 2.0x HiDPI (3360x2100 px) — More Space
#   - 1920x1200 @ 2.0x HiDPI (3840x2400 px) — Most Space
#
# Installs into writable Data volume /Library/Displays/Contents/Resources/Overrides/ (never touches SSV).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OVERRIDE_DIR="/Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610"
OVERRIDE_FILE="${OVERRIDE_DIR}/DisplayProductID-a00e"

if [[ "${1:-}" == "--uninstall" ]]; then
  sudo rm -f "$OVERRIDE_FILE"
  echo "Removed $OVERRIDE_FILE (reboot or log out/in to restore default display modes)."
  exit 0
fi

sudo mkdir -p "$OVERRIDE_DIR"
for f in "${OVERRIDE_DIR}"/DisplayProductID-*; do
  [ -e "$f" ] || [ -L "$f" ] || continue
  [ "$(basename "$f")" = "DisplayProductID-a00e" ] && continue
  sudo rm -f "$f"
done

NGPU_OVERRIDE="/private/var/ngpu/Library/Displays/Contents/Resources/Overrides/DisplayVendorID-610/DisplayProductID-a00e"
if [ -f "$NGPU_OVERRIDE" ]; then
  sudo cp -f "$NGPU_OVERRIDE" "$OVERRIDE_FILE"
else
  sudo python3 - "$ROOT" "$OVERRIDE_FILE" << 'PY'
import sys
from pathlib import Path

root = Path(sys.argv[1])
dest = Path(sys.argv[2])
sys.path.insert(0, str(root / "scripts"))
from yudi_hidpi import build_hidpi_override_xml

tmp = dest.with_name(dest.name + ".tmp")
tmp.write_bytes(build_hidpi_override_xml())
tmp.replace(dest)
PY
fi
sudo chown root:wheel "$OVERRIDE_FILE"
sudo chmod 644 "$OVERRIDE_FILE"
plutil -lint "$OVERRIDE_FILE"
echo "Installed native 5-tier 120Hz Retina HiDPI override -> $OVERRIDE_FILE"
echo "Note: reboot (or restart WindowServer) for CoreDisplay to expose all 5 HiDPI scaling tiers."
