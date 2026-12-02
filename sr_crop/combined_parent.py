"""Decode the camera-tested Games + ES sound image from a release archive.

The Extras packaging step encodes the combined main block into the updater
container. Its decoded form is the parent this build integrates into; the
archive name carries the hash the camera ran, so the decode is checked against
it before anything is written.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"vendor/caduceus-om3/firmware"))
import patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True, help="om3-extras-<hash>.zip")
    parser.add_argument("--out", type=Path, required=True, help="decoded main block to write")
    parser.add_argument("--expect", help="expected main-block sha256 (default: from the archive name)")
    args = parser.parse_args()

    expected = args.expect
    if not expected:
        match = re.search(r"om3-extras-([0-9a-f]{12})", args.package.name)
        if not match:
            raise SystemExit("Pass --expect; the archive name has no hash")
        expected = match.group(1)

    with zipfile.ZipFile(args.package) as archive:
        updater = archive.read("card/DCOLYMP/E1479999.BIN")
    components = patch.parse(updater)
    image = patch.decode(components[0]["enc"])
    digest = sha256(image).hexdigest()
    if not digest.startswith(expected):
        raise SystemExit(f"decoded {digest}, expected {expected}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(image)
    print(json.dumps({"package": args.package.name, "main_sha256": digest,
                      "bytes": len(image), "out": str(args.out)}))


if __name__ == "__main__":
    main()
