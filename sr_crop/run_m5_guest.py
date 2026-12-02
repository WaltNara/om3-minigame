"""Run the static Linux ARM JPEG worker against files in an isolated test root."""

import argparse
from pathlib import Path
import shutil
from uuid import uuid4

from qiling import Qiling
from qiling.const import QL_VERBOSE


def readv(guest, fd, vec, vlen):
    # Qiling 1.4.6 reports requested bytes even on a short read. musl uses
    # readv for stdio, so use the count actually read by the mapped file.
    stream = guest.os.fd[fd]
    count = 0
    for i in range(vlen):
        address = guest.mem.read_ptr(vec + 8*i, 4)
        size = guest.mem.read_ptr(vec + 8*i + 4, 4)
        data = stream.read(size)
        if data:
            guest.mem.write(address, data)
        count += len(data)
        if len(data) != size:
            break
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("program", "image", "output", "weights"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path")
    root = args.output.resolve().parent/f"m5-guest-{uuid4().hex}"
    root.mkdir()
    try:
        for source, filename in ((args.image, "input.jpg"), (args.weights, "weights.f32")):
            shutil.copyfile(source, root/filename)
        guest = Qiling([str(args.program.resolve()), "/input.jpg", "/output.jpg", "/weights.f32"],
                       rootfs=str(root), verbose=QL_VERBOSE.OFF)
        guest.os.set_syscall("readv", readv)
        guest.run()
        if guest.os.exit_code or not (root/"output.jpg").is_file():
            raise SystemExit(f"ARM JPEG worker failed with status {guest.os.exit_code}")
        if (root/"input.jpg").read_bytes() != args.image.read_bytes():
            raise SystemExit("ARM JPEG worker changed its source")
        with args.output.open("xb") as out, (root/"output.jpg").open("rb") as result:
            shutil.copyfileobj(result, out)
    finally:
        for name in ("input.jpg", "weights.f32", "output.jpg"):
            file = root/name
            if file.exists():
                # Qiling's Windows open shim can create a read-only file.
                file.chmod(0o600)
                file.unlink()
        root.rmdir()


if __name__ == "__main__":
    main()
