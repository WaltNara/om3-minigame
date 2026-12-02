#!/usr/bin/env bash
# Build and check the Games + ES sound + Enhance image.
#
#   sr_crop/run_combined.sh [extras package] [work dir] [python]
#
# The parent is the camera-tested Extras image decoded from its updater. The
# Enhance sections keep their replay addresses: the Games block ends at
# 0x60f932ec, so 0x60f93300..0x60f93800 is free, and the load boundary only
# has to grow to 0x60f95800. The three shared entry points are chained: our
# pass runs first and every other case falls through to the handler the
# combined parent installed there.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
package=${1:-$root/artifacts/om3-extras-8bf67c77473a.zip}
work=${2:-$root/work/sr-crop/combined}
python=${3:-$root/work/sr-accel-env/Scripts/python.exe}
dll=$root/work/sr-crop/native-m5/playback-service/m5-frame.dll
weights=$root/work/sr-crop/native-m5/graph/weights.f32
stock=$(ls "$root"/work/om-emu/unpacked/E147/*.OE.0100.bin)

cd "$root"
export OM_EMU_MODEL=E147
export UV_CACHE_DIR=$root/work/sr43-cache
run() { uv run --offline --no-project --python "$python" "$@"; }

if [ ! -f "$work/parent.bin" ]; then
  run sr_crop/combined_parent.py --package "$package" --out "$work/parent.bin"
fi
run sr_crop/package_m5_playback.py --assemble-only --enhance-stock "$stock" \
  --parent "$work/parent.bin" --work "$work"
run sr_crop/build_image.py --parent "$work/parent.bin" \
  --config "$work/enhance.json" --out "$work/image"

[ -f "$work/scene.jpg" ] || cp "$root/work/sr-crop/native-m5/enhance-dev/scene.jpg" "$work/"

echo "== combined menus =="
SR_IMAGE=$work/image/main.bin node sr_crop/playback.mjs "$work" "$python" combined \
  "$dll" "$weights" - - - > /dev/null

echo "== JPEG Edit rows =="
SR_IMAGE=$work/image/main.bin node sr_crop/playback.mjs "$work" "$python" probe \
  "$dll" "$weights" - - - > /dev/null
mv "$work/emulator.json" "$work/menu-probe.json"

echo "== Enhance end to end =="
SR_IMAGE=$work/image/main.bin SR_IMAGE_PATCHED=1 node sr_crop/playback.mjs "$work" \
  "$python" e2e "$dll" "$weights" - - "$work/enhance.json" > /dev/null

python - "$work/combined.json" "$work/menu-probe.json" "$work/emulator.json" "$work/image/image.json" <<'EOF'
import json, sys
combined, probe, e2e, image = (json.load(open(path, encoding="utf-8")) for path in sys.argv[1:5])
checks = combined["checks"]
rows = probe.get("rows") or []
print("parent load end:", hex(image["parent_load_end"]), "->", hex(image["load_end"]))
print("sections:", [(s["name"], hex(s["address"]), s["bytes"]) for s in image["sections"]])
print("ES sound row:", checks["soundRow"], "| choices:", checks["soundChoices"][-1:])
print("Games launcher:", checks["gamesLauncher"], "|", checks.get("gamesState"))
print("Enhance row:", "Enhance 2×" in rows, "| rows:", rows[:7])
print("card:", e2e["camera"], e2e["original"], "->", e2e["copy"])
print("bridge cases:", e2e["bridgeCases"], "| mailbox:", e2e["mailboxClaimedByFirmware"])
print("recorder:", e2e["recorderWroteFile"], "| dcf:", e2e["dcfNumberAdvanced"],
      "| busy closed:", e2e["busyClosed"], "| files:", e2e["cardFiles"])
assert checks["pass"], checks
assert "Enhance 2×" in rows
assert e2e["recorderWroteFile"] and e2e["dcfNumberAdvanced"] and e2e["busyClosed"]
assert e2e["cardFiles"] == 3
print("combined: pass")
EOF
