#!/usr/bin/env bash
# Build both isolation traces and compare them.
#
#   sr_crop/run_isolation.sh [work dir] [python]
#
# The first run leaves the image untouched (stock), the second applies
# enhance.json. Both drive the same input and the same observation points, so
# compare_isolation.py can attribute every difference to the patch.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=${1:-$root/work/sr-crop/native-m5/enhance-dev}
python=${2:-$root/work/sr-accel-env/Scripts/python.exe}
dll=$root/work/sr-crop/native-m5/playback-service/m5-frame.dll
weights=$root/work/sr-crop/native-m5/graph/weights.f32

cd "$root"
export OM_EMU_MODEL=E147

node sr_crop/playback.mjs "$work" "$python" isolation "$dll" "$weights" - - - \
  > /dev/null
node sr_crop/playback.mjs "$work" "$python" isolation "$dll" "$weights" - - \
  "$work/enhance.json" > /dev/null

python sr_crop/compare_isolation.py "$work"
