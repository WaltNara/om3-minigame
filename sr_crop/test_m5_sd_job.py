"""Check the SD startup script with a file-backed stand-in for the stock relay."""

import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import sys


def stage(path, data):
    path.write_bytes(data)
    path.chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shell", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    card = out/"card"
    card.mkdir(parents=True)
    worker = b'#!/bin/sh\ncp "$1" "$2"\n'
    model = b"relay test model"
    image = b"relay test image"
    stage(card/"M5CROP.BIN", worker)
    stage(card/"M5MODEL.BIN", model)
    stage(card/"M5IN.JPG", image)
    stage(out/"relay", b'''#!/bin/sh
case "$1" in
r) cp "./card/${2##*/}" "$3" ;;
w) cp "$2" "./card/${3##*/}"
   if [ -e ./fail-readback ] && [ "${3##*.}" = JPG ]; then
       printf damaged >"./card/${3##*/}"
   fi ;;
*) exit 1 ;;
esac
''')
    stage(out/"busybox", b'#!/bin/sh\nexec "$@"\n')
    template = Path(__file__).with_name("m5_sd_job.sh").read_text(encoding="utf-8")
    script = (template.replace("dir=/tmp/om3-m5", "dir=./jobtmp")
              .replace("bb=/bin/busybox", "bb=./busybox")
              .replace("relay=/usr/bin/sd_reader", "relay=./relay")
              .replace("pidof isc_file >/dev/null 2>&1", "[ -e ./wifi.active ]")
              .replace("sleep 6\n", ":\n")
              .replace("@WORKER@", sha256(worker).hexdigest())
              .replace("@MODEL@", sha256(model).hexdigest()))
    if sys.platform == "win32":
        # MSYS lacks RLIMIT_FSIZE. The production script sets it under Linux.
        script = script.replace("ulimit -f 32768; ", "")
    stage(out/"loader.sh", script.encode("utf-8"))

    def run(status=0):
        result = subprocess.run([args.shell, "loader.sh", "run"], cwd=out, capture_output=True,
                                timeout=15)
        if result.returncode != status or (out/"jobtmp").exists():
            raise AssertionError((result.returncode, result.stdout, result.stderr))

    request = card/"M5REQ.TXT"
    run()
    assert len(list(card.iterdir())) == 3
    request.write_bytes(b"OM3M5-1 000001\n")
    (out/"wifi.active").touch()
    run()
    assert not (card/"M5000001.JPG").exists()
    (out/"wifi.active").unlink()
    (card/"M5CROP.BIN").write_bytes(worker + b"\n")
    run(1)
    assert not (card/"M5000001.JPG").exists()
    (card/"M5CROP.BIN").write_bytes(worker)
    run()
    assert (card/"M5000001.JPG").read_bytes() == image
    assert (card/"M5000001.OK").read_bytes() == b"OM3M5-1 000001 verified\n"
    (card/"M5IN.JPG").write_bytes(b"a different photo")
    run()
    assert (card/"M5000001.JPG").read_bytes() == image
    request.write_bytes(b"OM3M5-1 000002\n")
    (out/"fail-readback").touch()
    run(1)
    assert not (card/"M5000002.OK").exists()
    print("PASS idle, Wi-Fi, payload hash, successful readback, repeat job and failed readback")


if __name__ == "__main__":
    main()
