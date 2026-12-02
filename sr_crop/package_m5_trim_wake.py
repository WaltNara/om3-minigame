"""Build the limited E147 playback-to-A53 wake test from the body-tested M5 package."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

from package_m5_sd import ROOT, UPDATE, digest, check, patch, layout

PARENT = "a03fccf306a811fe957cce273996b07bfc21e24586864f08dbc372d56b187559"
MAIN_BASE = 0x60021020
ENTRY = 0x60F93400
CALL = 0x618F6A9A
STOCK_CALL = bytes.fromhex("ddf12ffffff054")


def member_digest(stream):
    hasher = sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        hasher.update(block)
    return hasher.hexdigest()


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    tool = ROOT/"work/toolchain"
    src = Path(__file__).with_name("m5_trim_wake.s")
    obj, elf, code = (out/name for name in ("wake.o", "wake.elf", "wake.bin"))
    subprocess.run([tool/"gas/as-new.exe", "-o", obj, src], check=True)
    subprocess.run([tool/"ld/ld-new.exe", "-Ttext", hex(ENTRY), "-e", "m5_trim_wake",
                    "--defsym", "queue_write_16=0x60318c80", "--defsym", "stock_resize=0x618e9a8b",
                    "-o", elf, obj], check=True)
    subprocess.run([tool/"binutils/objcopy.exe", "-O", "binary", "-j", ".text", elf, code],
                   check=True)
    return code


def put_hook(updater, code):
    check(digest(updater) == PARENT, "Expected the verified body-tested updater")
    header = updater[:32]
    check(struct.unpack_from("<I", header, 12)[0] == 0x1ffffc0, "Unexpected main image size")
    end = 0x2000000
    original = patch.decode(updater[32:end-32])
    image = bytearray(original)

    def index(address):
        return address-MAIN_BASE

    def word(address):
        return struct.unpack_from("<I", original, index(address))[0]

    section = 0x60029b28+5*12
    getter = word(0x600477b0+5*4)
    section_end = word(getter+2)
    check(word(section) == 0x60adc000 and word(section+4) == 0x50abb000 and
          word(section+8) == 1 and getter == 0x60045e9a and section_end == 0x60f93800 and
          0 < len(code) <= section_end-ENTRY, "Expected previously loaded games section tail")
    check(original[index(CALL):index(CALL)+7] == STOCK_CALL and
          original[index(ENTRY):index(section_end)] == b"\xff"*(section_end-ENTRY),
          "Stock Trim call or loaded padding differs")
    image[index(CALL):index(CALL)+7] = b"\xdd"+struct.pack("<i", ENTRY-CALL)+STOCK_CALL[-2:]
    image[index(ENTRY):index(ENTRY)+len(code)] = code
    trailer = bytearray(updater[end-32:end])
    struct.pack_into("<I", trailer, 28, -(patch.wordsum(header)+patch.wordsum(image)+
                                         patch.wordsum(trailer[:28])) & 0xffffffff)
    candidate = header+patch.encode(image)+trailer+updater[end:]
    check(patch.decode(candidate[32:end-32]) == image and candidate[end:] == updater[end:],
          "Candidate verification failed")
    layout(candidate)  # Checks the preserved A53 resource component.
    return candidate


def package(args, code):
    replay = json.loads(args.replay.read_text(encoding="utf-8"))
    check(replay.get("wakeBinarySha256") == digest(code) and
          replay.get("wakeRequests") == 2 and replay.get("scalerCalls") == 4 and
          replay.get("powerCalls") == ["load", "start"] and
          replay.get("playbackSelectedCopy") and replay.get("originalBytesPreserved") and
          replay.get("savedPixelsVerified"), "Wake hook has not passed the E147 replay")
    with ZipFile(args.parent) as parent:
        parent_sums = dict(reversed(line.split("  ", 1)) for line in
                           parent.read("SHA256SUMS").decode().splitlines())
        check(parent.testzip() is None, "Input archive CRC check failed")
        updater = put_hook(parent.read(UPDATE), code)
        identity = digest(updater)
        output = args.out/f"om3-m5-trim-wake-{identity[:12]}.zip"
        new = {
            "README.md": Path(__file__).with_name("M5_TRIM_WAKE_TEST.md").read_bytes(),
            "BATCH_README.md": Path(__file__).with_name("M5_SD_CANDIDATE.md").read_bytes(),
            UPDATE: updater,
            "job/M5REQ.TXT": b"OM3M5-1 000002\n",
            "evidence/trim-wake.json": (json.dumps({
                "updater_sha256": identity, "parent_updater_sha256": PARENT,
                "body_wake_test": "pending", "hook": hex(CALL), "entry": hex(ENTRY),
                "replay": replay,
            }, indent=2)+"\n").encode(),
        }
        with ZipFile(output, "x", ZIP_DEFLATED, compresslevel=4) as target:
            hashes = {}
            for name, data in new.items():
                target.writestr(name, data)
                hashes[name] = digest(data)
            for name in parent.namelist():
                if name in new or name == "SHA256SUMS" or name.endswith("/"):
                    continue
                data = parent.read(name)
                check(digest(data) == parent_sums[name], f"Input manifest mismatch for {name}")
                target.writestr(name, data)
                hashes[name] = digest(data)
            target.writestr("SHA256SUMS", "".join(f"{value}  {name}\n" for name, value in sorted(hashes.items())))
    with ZipFile(output) as result:
        for name, value in hashes.items():
            with result.open(name) as stream:
                check(member_digest(stream) == value, f"Archive verification failed for {name}")
    print(output)
    print(f"Updater SHA-256 {identity}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--parent", type=Path)
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if bool(args.parent) != bool(args.replay) or bool(args.replay) != bool(args.out):
        parser.error("--parent, --replay and --out must be supplied together")
    code = build(args.work)
    if args.parent:
        package(args, code.read_bytes())
    else:
        print(code)


if __name__ == "__main__":
    main()
