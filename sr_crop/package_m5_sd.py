"""Build a local E147 SD-triggered SESR-M5 firmware candidate and stock restore."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"vendor/caduceus-om3/firmware"))
import patch

BASE_UPDATER = "c3cee761ecfda48c7e2a9ab7c4179e601c916080f58bc0dee9959efc2b9e4f69"
STOCK_UPDATER = "8c133084414533159f587bf46bfb4152714c4074312a47c8d8503e33d605696d"
OUTER = 0x05a00000
INNER = 0x293ffe0
SQUASHFS = 0x2eb0fe0
SLOT = 0xb60000
HOOK = b"etc/init.d/S99zzom3m5"
SPLIT = b"#\n# START OF DATA - DO NOT MODIFY\n#\n"
UPDATE = "card/DCOLYMP/E1479999.BIN"
RESTORE = "restore/DCOLYMP/E1479999.BIN"


def digest(data):
    return sha256(data).hexdigest()


def check(flag, detail):
    if not flag:
        raise ValueError(detail)


def pseudo_records(file):
    header, contents = file.split(SPLIT, 1)
    records = {}
    for line in header.splitlines():
        if b" R " in line:
            path, meta = line.split(b" R ", 1)
            info, size, at, sparse = meta.rsplit(b" ", 3)
            size, at = int(size), int(at)
            check(size >= 0 and 0 <= at <= len(contents)-size, "Invalid pseudo filesystem record")
            signature = (info, sparse, size, digest(contents[at:at+size]))
        else:
            path = line
            signature = line
        check(path not in records, "Duplicate pseudo filesystem record")
        records[path] = signature
    return header, contents, records


def rebuild(original, loader, tool_directory, work, mkfs):
    unsquash = tool_directory/("unsquashfs.exe" if sys.platform == "win32" else "unsquashfs")
    mksquash = tool_directory/("mksquashfs.exe" if sys.platform == "win32" else "mksquashfs")

    def unpack(image, target):
        subprocess.run([unsquash, "-pf", target, "-processors", "2", "-no-progress", image],
                       check=True)
        return target.read_bytes()

    def repack(source, target):
        subprocess.run([mksquash, "-", target, "-pf", source, "-comp", "lzo", "-b", "131072",
                        "-nopad", "-mkfs-time", str(mkfs), "-exports", "-processors", "2",
                        "-no-progress"], check=True)

    original_path = work/"stock.squashfs"
    original_path.write_bytes(original)
    stock_pseudo = work/"stock.pseudo"
    head, contents, stock = pseudo_records(unpack(original_path, stock_pseudo))
    roundtrip = work/"no-change.squashfs"
    repack(stock_pseudo, roundtrip)
    check(roundtrip.read_bytes() == original, "No-change root filesystem rebuild differs from stock")
    check(HOOK not in stock, "The startup hook already exists")
    entry = f" R {mkfs} 755 0 0 {len(loader)} {len(contents)} 0\n".encode("ascii")
    new_pseudo = work/"candidate-input.pseudo"
    new_pseudo.write_bytes(head + HOOK + entry + SPLIT + contents + loader)
    candidate_path = work/"candidate.squashfs"
    repack(new_pseudo, candidate_path)
    candidate = candidate_path.read_bytes()
    check(len(candidate) <= SLOT, "Rebuilt root filesystem exceeds its fixed flash slot")
    _, _, records = pseudo_records(unpack(candidate_path, work/"candidate-check.pseudo"))
    actual = records.pop(HOOK)
    expected = (f"{mkfs} 755 0 0".encode("ascii"), b"0", len(loader), digest(loader))
    check(actual == expected and records == stock, "Unexpected change in root filesystem contents or metadata")
    return candidate


def layout(updater):
    outer = updater[OUTER:OUTER+32]
    check(outer[:4] == b"OE\x14\x70" and struct.unpack_from("<H", outer, 20)[0] == 0x0106,
          "Expected the E147 resource component")
    size = struct.unpack_from("<I", outer, 12)[0]
    tail = OUTER+32+size
    trailer = updater[tail:tail+32]
    check(trailer[:28] == outer[:28] and tail == 0xe2dffe0 and tail+32 < len(updater),
          "Unexpected updater component bounds")
    decoded = bytearray(patch.decode(updater[OUTER+32:tail]))
    check((patch.wordsum(outer)+patch.wordsum(decoded)+patch.wordsum(trailer)) & 0xffffffff == 0,
          "Resource component checksum does not match")
    nested = decoded[INNER:INNER+32]
    check(nested[:4] == b"OE\x14\x70" and struct.unpack_from("<H", nested, 20)[0] == 6,
          "Expected the nested A53 block")
    nested_tail = INNER+32+struct.unpack_from("<I", nested, 12)[0]
    # This resource bundle's nested descriptor and trailer are identical.
    # Their final words are zero in stock. Only the outer transport has a sum.
    check(nested_tail == 0x3d3ffc0 and nested == decoded[nested_tail:nested_tail+32] and
          nested[-4:] == bytes(4), "Unexpected nested block bounds or trailer")
    address, length = struct.unpack_from("<II", decoded, INNER+32+3*16)
    next_address = struct.unpack_from("<I", decoded, INNER+32+4*16)[0]
    check(address == 0x48771000 and length == SLOT and next_address == address+length
          and INNER+address-0x48200000 == SQUASHFS and SQUASHFS+SLOT < nested_tail,
          "A53 slot address or reserved length changed")
    return decoded, tail, nested_tail


def compose(base, stock, replacement, original):
    body, trailer, inner_trailer = layout(base)
    check(body[SQUASHFS:SQUASHFS+SLOT] == original.ljust(SLOT, b"\0"),
          "Extras did not contain the verified stock root filesystem")
    stock_body, _, stock_nested_trailer = layout(stock)
    check(stock_nested_trailer == inner_trailer and
          body[INNER:inner_trailer+32] == stock_body[INNER:inner_trailer+32],
          "The original A53 block differs between stock and Extras")
    del stock_body
    body[SQUASHFS:SQUASHFS+SLOT] = replacement.ljust(SLOT, b"\0")
    outer_tail = bytearray(base[trailer:trailer+32])
    outer_check = -(patch.wordsum(base[OUTER:OUTER+32])+patch.wordsum(body)
                    +patch.wordsum(outer_tail[:28])) & 0xffffffff
    struct.pack_into("<I", outer_tail, 28, outer_check)
    result = base[:OUTER+32]+patch.encode(body)+outer_tail+base[trailer+32:]
    del body
    roundtrip, _, inner_roundtrip = layout(result)
    check(result[:OUTER+32] == base[:OUTER+32] and result[trailer+32:] == base[trailer+32:]
          and len(result) == len(base)
          and inner_roundtrip == inner_trailer, "Changed active main firmware or component layout")
    check(roundtrip[SQUASHFS:SQUASHFS+SLOT] == replacement.ljust(SLOT, b"\0"),
          "The completed updater does not contain the expected filesystem")
    before, _, _ = layout(base)
    check(roundtrip[:SQUASHFS] == before[:SQUASHFS] and
          roundtrip[SQUASHFS+SLOT:] == before[SQUASHFS+SLOT:],
          "A change escaped the root filesystem")
    return result


def package(args):
    worker, model = args.worker.read_bytes(), args.weights.read_bytes()
    arm_receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    check(arm_receipt["arm_worker_sha256"] == digest(worker) and
          arm_receipt["weights_sha256"] == digest(model) and
          arm_receipt["host_arm_jpeg_byte_identical"] and arm_receipt["original_preserved"] and
          arm_receipt["collision_rejected"] and arm_receipt["orientation_rejected"] and
          arm_receipt["truncation_rejected"], "The supplied payload did not pass the ARM JPEG test")
    image = args.image.read_bytes()
    check(digest(image) == arm_receipt["input_sha256"], "The sample differs from the tested JPEG")
    loader = (Path(__file__).with_name("m5_sd_job.sh").read_text(encoding="utf-8")
              .replace("@WORKER@", digest(worker)).replace("@MODEL@", digest(model)).encode("utf-8"))
    args.work.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(args.extras) as baseline:
        base, stock = baseline.read(UPDATE), baseline.read(RESTORE)
        check(digest(base) == BASE_UPDATER and digest(stock) == STOCK_UPDATER,
              "Expected the camera-tested Extras updater and exact stock restore")
        original = args.squashfs.read_bytes()
        mkfs = struct.unpack_from("<I", original, 8)[0]
        baseline_layout, _, _ = layout(base)
        size = struct.unpack_from("<Q", baseline_layout, SQUASHFS+40)[0]
        check(size == len(original) and original == baseline_layout[SQUASHFS:SQUASHFS+size],
              "Expected the filesystem extracted from this E147 updater")
        del baseline_layout
        modified = rebuild(original, loader, args.tools.resolve(), args.work, mkfs)
        candidate = compose(base, stock, modified, original)
        identity = digest(candidate)
        del base, stock
        report = {
            "firmware": "OM-3 E147 build 1100",
            "candidate_sha256": identity, "parent_sha256": BASE_UPDATER,
            "stock_restore_sha256": STOCK_UPDATER, "unchanged_main_component": True,
            "rootfs_slot_bytes": SLOT, "stock_rootfs_sha256": digest(original),
            "rootfs_rebuilt_sha256": digest(modified), "rootfs_rebuilt_bytes": len(modified),
            "startup_script_sha256": digest(loader),
            "rootfs_noop_bit_identical": True, "boot_and_stock_sd_relay_on_camera": "unverified",
            "arm_jpeg_test": arm_receipt,
        }
        files = {
            "README.md": Path(__file__).with_name("M5_SD_CANDIDATE.md").read_bytes(),
            "Verify-Package.ps1": (ROOT/"build/Verify-Package.ps1").read_bytes(),
            "card/OM3MOD/SR/M5CROP.BIN": worker,
            "card/OM3MOD/SR/M5MODEL.BIN": model,
            "job/M5REQ.TXT": b"OM3M5-1 000001\n", "job/M5IN.JPG": image,
            "evidence/m5-candidate.json": (json.dumps(report, indent=2)+"\n").encode(),
            "evidence/m5-startup.sh": loader,
            "JPEG-LICENSE.md": (args.jpeg/"LICENSE.md").read_bytes(),
            "JPEG-README.ijg": (args.jpeg/"README.ijg").read_bytes(),
            "AIMET-LICENSE.md": args.aimet_license.read_bytes(),
            UPDATE: candidate,
        }
        baseline_checks = {}
        for line in baseline.read("SHA256SUMS").decode("utf-8").splitlines():
            sha, name = line.split("  ", 1)
            baseline_checks[name] = sha
        args.out.mkdir(parents=True, exist_ok=True)
        archive = args.out/f"om3-m5-sd-experimental-{identity[:12]}.zip"
        for name in baseline.namelist():
            if (name in files and name != "README.md") or name == "SHA256SUMS" or name.endswith("/"):
                continue
            data = baseline.read(name)
            check(digest(data) == baseline_checks[name], f"Incorrect baseline file {name}")
            files["BASELINE_README.md" if name == "README.md" else name] = data
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=4) as out:
            for name, data in files.items():
                out.writestr(name, data)
            checks = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(files.items()))
            out.writestr("SHA256SUMS", checks)
        with zipfile.ZipFile(archive) as saved:
            for line in saved.read("SHA256SUMS").decode().splitlines():
                expected, name = line.split("  ", 1)
                check(digest(saved.read(name)) == expected, f"Written package mismatch for {name}")
    print(f"{archive}\nCandidate SHA-256 {identity}\nRoot filesystem {len(modified):,} of {SLOT:,} bytes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("worker", "weights", "image", "receipt", "extras", "squashfs", "jpeg",
                 "tools", "work", "out", "aimet-license"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    package(parser.parse_args())


if __name__ == "__main__":
    main()
