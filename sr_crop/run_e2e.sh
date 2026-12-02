#!/usr/bin/env bash
# Run the end-to-end Enhance replay and print the evidence it produced.
#
#   sr_crop/run_e2e.sh [work dir] [python]
#
# The replay drives the private play-image command through the bridge and the
# A53 exchange, hands the doubled pool to the workstation codec in place of the
# camera's encoder IP, and lets the camera's own recorder name, write and
# register the file. A second pass proves the DCF number advances; the Busy
# destroy method is then observed clearing the phase and job words.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
work=${1:-$root/work/sr-crop/native-m5/enhance-dev}
python=${2:-$root/work/sr-accel-env/Scripts/python.exe}
dll=$root/work/sr-crop/native-m5/playback-service/m5-frame.dll
weights=$root/work/sr-crop/native-m5/graph/weights.f32

cd "$root"
export OM_EMU_MODEL=E147

node sr_crop/playback.mjs "$work" "$python" e2e "$dll" "$weights" - - \
  "$work/enhance.json" > /dev/null

python - "$work/emulator.json" <<'EOF'
import json, sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
keys = ("camera", "original", "copy", "recorderWroteFile", "dcfNumberAdvanced",
        "busyClosed", "cardFiles", "encoderBoundary", "copySha256")
for key in keys:
    print(f"{key}: {report.get(key)}")
assert report["recorderWroteFile"] and report["dcfNumberAdvanced"] and report["busyClosed"]
assert report["cardFiles"] == 3, report["cardFiles"]
print("e2e: pass")
EOF
