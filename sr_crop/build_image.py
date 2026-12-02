"""Assemble an E147 main block that already contains the Enhance sections.

The replay applies `enhance.json` to a running image. A camera needs the same
bytes in flash, plus a load boundary that covers them: the boot loader only
copies up to the word the load-end getter returns, so a section placed above it
would never reach RAM. This script writes the sections, applies the recorded
patches after checking every expected byte, raises that boundary and reports
what it changed. It builds a raw main block, not an updater.
"""

import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import struct

BASE = 0x60021020
LOAD_END = 0x60045E9C
GETTER = 0x60045E9A
GETTER_OPCODE = bytes.fromhex("fccc")
BLOCK = 0x800


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, required=True, help="decoded E147 main block")
    parser.add_argument("--config", type=Path, required=True, help="enhance.json from the replay build")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--load-end", type=lambda value: int(value, 16))
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    image = bytearray(args.parent.read_bytes())

    def at(address, count):
        start = address-BASE
        if start < 0 or start+count > len(image):
            raise ValueError(f"{address:#x} is outside the main block")
        return bytes(image[start:start+count])

    def put(address, data):
        image[address-BASE:address-BASE+len(data)] = data

    sections = []
    for address_key, file_key in (("bridgeAddress", "bridge"), ("workerAddress", "worker"),
                                  ("uiAddress", "ui"), ("submitAddress", "submit"),
                                  ("adapterAddress", "adapter"), ("traceAddress", "trace"),
                                  ("asyncSaveAddress", "asyncSave"),
                                  ("dmlCaptureAddress", "dmlCapture"),
                                  ("dmlBootGateAddress","dmlBootGate"),
                                  ("dmlOutputAddress","dmlOutput"), ("dmlSharedAddress","dmlShared")):
        if file_key not in config:
            continue
        body = (args.config.parent/config[file_key]).read_bytes()
        sections.append((config[address_key], file_key, body))
    sections.sort()
    for (address, name, body), following in zip(sections, sections[1:]+[(1 << 32, "", b"")]):
        if address+len(body) > following[0]:
            raise ValueError(f"{name} at {address:#x} overlaps the next section")
        padding = at(address, len(body))
        if set(padding) != {0xFF}:
            used = next(i for i, value in enumerate(padding) if value != 0xFF)
            raise ValueError(f"{name} would overwrite {address+used:#x} in the parent")

    if at(GETTER, 2) != GETTER_OPCODE:
        raise ValueError("The load-end getter is not the expected immediate load")
    parent_end = struct.unpack_from("<I", image, LOAD_END-BASE)[0]
    needed = max((address+len(body) for address, _, body in sections), default=0)
    load_end = args.load_end or (needed+BLOCK-1)//BLOCK*BLOCK
    if load_end < needed or load_end < parent_end:
        raise ValueError(f"Load end {load_end:#x} does not cover the sections and the parent")

    applied = []
    for patch in config["patches"]:
        code = bytes.fromhex(patch["bytes"])
        if at(patch["address"], len(code)).hex() != patch["expected"]:
            raise ValueError(f"Unexpected bytes at {patch['address']:#x}")
        put(patch["address"], code)
        applied.append(patch["address"])
    for address, _, body in sections:
        put(address, body)
    struct.pack_into("<I", image, LOAD_END-BASE, load_end)

    # Every byte that differs from the parent must belong to a declared patch, a
    # placed section or the load-end word. Anything else is an accidental edit.
    declared = bytearray(len(image))
    for patch in config["patches"]:
        start = patch["address"]-BASE
        declared[start:start+len(bytes.fromhex(patch["bytes"]))] = b"\x01"*len(bytes.fromhex(patch["bytes"]))
    for address, _, body in sections:
        start = address-BASE
        declared[start:start+len(body)] = b"\x01"*len(body)
    declared[LOAD_END-BASE:LOAD_END-BASE+4] = b"\x01\x01\x01\x01"
    original = args.parent.read_bytes()
    stray = [index+BASE for index, (before, after) in enumerate(zip(original, image))
             if before != after and not declared[index]]
    if stray:
        raise ValueError(f"{len(stray)} unexplained byte(s), first at {stray[0]:#x}")

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out/"main.bin").write_bytes(image)
    # The lab boots through patch overlays rather than a replaced block, so
    # emit the same difference in its documented format for a boot check.
    patches = []
    start = 0
    while start < len(image):
        if image[start] == original[start]:
            start += 1
            continue
        end = start
        while end < len(image) and image[end] != original[end] and end-start < 0x400:
            end += 1
        patches.append({"block": "main", "offset": start,
                        "old": base64.b64encode(original[start:end]).decode("ascii"),
                        "new": base64.b64encode(bytes(image[start:end])).decode("ascii")})
        start = end
    (args.out/"patch.json").write_text(json.dumps({"patches": patches}, indent=2)+"\n", encoding="utf-8")
    manifest = {
        "parent_sha256": sha256(args.parent.read_bytes()).hexdigest(),
        "main_sha256": sha256(image).hexdigest(),
        "parent_load_end": parent_end,
        "load_end": load_end,
        "sections": [{"name": name, "address": address, "bytes": len(body),
                      "sha256": sha256(body).hexdigest()} for address, name, body in sections],
        "patches": [{"address": address} for address in applied],
        "status": "raw main block for the emulator; an updater needs the payload checksums",
    }
    (args.out/"image.json").write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({"main_sha256": manifest["main_sha256"], "load_end": hex(load_end),
                      "sections": [(name, hex(address), len(body)) for address, name, body in sections]}))


if __name__ == "__main__":
    main()
