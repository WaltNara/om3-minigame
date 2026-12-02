"""Create offline E147 boot controls from the exact failed updater."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import zipfile

from package_m5_sd import SLOT, SQUASHFS, layout
from package_m5_testpack import stock_main


BASE = 0x60021020
FAILED = "866733e5ef319f78d00773f0564f6270b20b94d0ac5525e11ad8fc560f6c412e"
PARENT_MAIN = "8bf67c77473aafecd0f6f7ef07d4e31e8aaa8a737f26ec1f87a79a6936533afa"
DIAGNOSTIC_MAIN = "acdd59800ea7a73f7cdd7e2eff740603e83d4c0adc42a7c5d4c9f087d88524ec"
DRIVER_HOOKS = {0x6082ba15: 6, 0x6082ba97: 6, 0x6082bb19: 5, 0x6082bbe0: 6}
LOAD_ENDS = (0x60045e94, 0x60045e9c)


def digest(data):
    return sha256(data).hexdigest()


def at(address, length):
    return slice(address-BASE, address-BASE+length)


def extract_updater(path):
    with zipfile.ZipFile(path) as archive:
        return archive.read("card/DCOLYMP/E1479999.BIN")


def loader_table(main):
    stages = []
    for index in range(10):
        getter, = struct.unpack_from("<I", main, 0x600477b0-BASE+4*index)
        target, flash, flags = struct.unpack_from("<3I", main, 0x60029b28-BASE+12*index)
        if main[at(getter, 2)] != bytes.fromhex("fccc"):
            raise ValueError(f"Stage {index+1} no longer loads an immediate end address")
        end, = struct.unpack_from("<I", main, getter-BASE+2)
        stages.append({"id":index+1, "getter":getter, "target":target,
                       "flash":flash, "flags":flags, "end":end, "bytes":end-target})
    for stage, next_stage in zip(stages, stages[1:]+[{"target": BASE+len(main)}]):
        if (stage["bytes"] <= 0 or stage["bytes"] % 0x800
                or stage["end"] > next_stage["target"]
                or stage["flash"] + 0x10021000 != stage["target"]):
            raise ValueError(f"Stage {stage['id']} exceeds the expected E147 overlay bounds")
    return stages


def audit(args):
    failed_updater = extract_updater(args.failed)
    parent_updater = extract_updater(args.parent)
    failed, parent = stock_main(failed_updater), stock_main(parent_updater)
    diagnostic = args.diagnostic.read_bytes()
    if (digest(failed_updater) != FAILED or digest(parent) != PARENT_MAIN
            or digest(diagnostic) != DIAGNOSTIC_MAIN):
        raise ValueError("Boot audit inputs differ from the recorded camera images")
    failed_body, _, _ = layout(failed_updater)
    parent_body, _, _ = layout(parent_updater)
    stop = SQUASHFS+SLOT
    if (failed_body[:SQUASHFS] != parent_body[:SQUASHFS]
            or failed_body[stop:] != parent_body[stop:]):
        raise ValueError("Failed updater changed Extras resources outside the A53 filesystem")
    args.out.mkdir(parents=True, exist_ok=False)
    layout_only = bytearray(parent)
    for address, size in ((0x60a90000,0x34000),(0x60f98000,0xa6800),
                          *((end,4) for end in LOAD_ENDS)):
        layout_only[at(address,size)] = failed[at(address,size)]
    hooks_only = bytearray(layout_only)
    hooks_only[at(0x60f96800,4352)] = failed[at(0x60f96800,4352)]
    for address, size in DRIVER_HOOKS.items():
        hooks_only[at(address,size)] = failed[at(address,size)]

    images = {"parent":parent, "diagnostic":diagnostic, "failed":failed,
              "layout-only":layout_only, "layout-and-hooks":hooks_only}
    if args.candidate:
        candidate = args.candidate.read_bytes()
        if loader_table(candidate) != loader_table(failed):
            raise ValueError("Boot gate candidate changed the loader layout of the failed image")
        allowed = bytearray(candidate)
        allowed[at(0x60a8f740,0xc0)] = failed[at(0x60a8f740,0xc0)]
        for address, size in DRIVER_HOOKS.items():
            allowed[at(address,size)] = failed[at(address,size)]
        if allowed != failed:
            raise ValueError("The candidate changed bytes outside the early boot gates")
        images["boot-gates"] = candidate
    if args.spatial_candidate:
        spatial = args.spatial_candidate.read_bytes()
        if not args.candidate or loader_table(spatial) != loader_table(candidate):
            raise ValueError("Spatial candidate must use the verified boot-gate layout")
        allowed = bytearray(spatial)
        # The UI calls bridge symbols whose addresses move with the longer watchdog.
        for address, size in ((0x60a8f740,0xc0), (0x60f93300,0xd00), (0x60f94800,0x800),
                              (0x60f96800,0x1800), (0x60f98000,4)):
            allowed[at(address,size)] = candidate[at(address,size)]
        if args.release_trace:
            for address,size in ((0x60f96000,0x200),(0x60f96200,0x600)):
                allowed[at(address,size)] = candidate[at(address,size)]
        if spatial[at(0x60f98000,4)] == b"LDEX":
            allowed[at(0x60f98080,0xea0)] = candidate[at(0x60f98080,0xea0)]
        if spatial[at(0x60f98000,4)] == b"LDCA":
            allowed[at(0x60ac0000,0x4000)] = candidate[at(0x60ac0000,0x4000)]
        if allowed != candidate or spatial[at(0x60f98000,4)] not in (b"LD3S", b"LDC5", b"LDEX", b"LDCA"):
            raise ValueError("Spatial candidate changed bytes outside its known firmware sections")
        images["spatial"] = spatial
    report = {}
    for name, image in images.items():
        (args.out/f"{name}.bin").write_bytes(image)
        report[name] = {"sha256":digest(image), "stages":loader_table(image)}
    (args.out/"boot-layout.json").write_text(json.dumps({
        "failed_updater_sha256": digest(failed_updater),
        "resources_outside_rootfs_match_parent": True,
        "images": report,
    },indent=2)+"\n",encoding="utf-8")
    for name in images:
        stages = report[name]["stages"]
        print(f"{name:16} stage 4 end {stages[3]['end']:#010x}  stage 6 end {stages[5]['end']:#010x}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("parent","failed","diagnostic","out"):
        parser.add_argument(argument,type=Path)
    parser.add_argument("--candidate",type=Path,help="Raw main with the stage-4 boot gates")
    parser.add_argument("--spatial-candidate",type=Path,help="Spatial main with the same overlay layout")
    parser.add_argument("--release-trace",action="store_true",help="Allow the release trace stubs and their call sites")
    audit(parser.parse_args())
