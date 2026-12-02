"""Build a gated E147 Enhance TEST pack from the stock updater and source files.

Run with the project's uv Python. All intermediate files stay under --work.
The archive includes replay evidence for the same source-built main block.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zipfile

from package_m5_sd import HOOK, SQUASHFS, SLOT, STOCK_UPDATER, check, compose, digest, layout, rebuild
from package_m5_playback import assemble_enhance
import patch

HERE = Path(__file__).resolve().parent
def run(*argv):
    subprocess.run([str(arg) for arg in argv], check=True)


def stock_main(raw):
    components = patch.parse(raw)
    return patch.decode(components[0]["enc"])


def replace_main(raw, expected_main, new_main):
    components = patch.parse(raw)
    check(patch.decode(components[0]["enc"]) == expected_main,
          "The parent updater does not have the verified stock main component")
    check(len(new_main) == len(expected_main), "Main component size changed")
    header, trailer = components[0]["hdr"], bytearray(components[0]["trl"])
    struct.pack_into("<I", trailer, 28, 0)
    struct.pack_into("<I", trailer, 28,
                     -(patch.wordsum(header) + patch.wordsum(new_main)
                       + patch.wordsum(trailer)) & 0xffffffff)
    result = (header + patch.encode(new_main) + trailer +
              b"".join(c["hdr"] + c["enc"] + c["trl"] for c in components[1:]))
    check(len(result) == len(raw) and patch.decode(patch.parse(result)[0]["enc"]) == new_main,
          "Updater main component failed its encoding round trip")
    check((patch.wordsum(header) + patch.wordsum(new_main) + patch.wordsum(trailer)) & 0xffffffff == 0,
          "Main component checksum failed")
    return result


def require_evidence(directory, main_sha256):
    filenames = ("picker.json", "cancel-then-crop.json", "emulator.json",
                 "isolation-stock.json", "isolation-patched.json", "native-stack.json")
    evidence = {name: (directory/name).read_bytes() for name in filenames}
    picker, cancel, recorder, _, isolation, stack = (json.loads(evidence[name]) for name in filenames)
    check(all(report.get("mainSha256") == main_sha256
              for report in (picker, cancel, recorder, isolation, stack)),
          "The replay used a different main block")
    check(all(stack.get(key) is True for key in (
              "oldObjectAllocatorRefusedStack", "nativeKernelAllocatedStack",
              "nativeTaskActivatedAndReturned", "nativeTaskReused"))
          and stack["finishedJobs"] == [1, 2],
          "Native kernel task or stack allocation was not verified")
    check(picker["wizardIds"] == [58, 0x7F0B, 80, 81]
          and picker["submitted"] == [{"phase": 3, "crop": [36, 42, 160, 120]}],
          "Enhance picker did not submit the selected area")
    check(cancel["wizardIds"] == [58, 0x7F0B, 80, 58, 62, 80, 81]
          and cancel["submitted"] == [{"phase": 0, "crop": [36, 42, 160, 120]}],
          "Cancel and ordinary Crop did not complete in the same session")
    check(recorder["confirmedSaveEncoderRequests"] == [
              {"handle": 2, "size": [160, 120]}, {"handle": 2, "size": [320, 240]}]
          and all(recorder.get(key) is True for key in
                  ("recorderWroteFile", "dcfNumberAdvanced", "originalBytesPreserved",
                   "busyClosed", "stockTrimUsesStockScaler", "imagePoolCommit", "nativeBarClearedOnError",
                   "nativeBusyBeforeSave", "mediaPreflightRejectedBeforeOperation",
                   "nativeBarClearedOnSuccess", "lateProgressIgnored"))
          and recorder["confirmedSaveMediaChecks"] == [[11, 12, 120, 160, 1]] + [[11, 12, 320, 240, 1]]*5
          and recorder["confirmedSaveFailureSnapshots"] == [0x3901]
          and recorder["earlySaveSnapshots"] == [
              [18, 1, 0x3903], [50, 1, 0xffffffdf], [50, 2, 0xffffffe7], [51, 1, 1]]
          and recorder["nativeBarWidths"] == [0, 71, 219, 293],
          "Save handoff, recorder, or progress replay failed")
    check({"full-bus-admission", "bus-success", "short-bus-bank", "unowned-bus-buffer",
           "overlapping-bus-buffers", "bus-copy-error"} <= set(recorder["bridgeCases"]),
          "Playback bus or allocation replay missing")
    run(sys.executable, HERE/"compare_isolation.py", directory)
    return {f"evidence/{name}": content for name, content in evidence.items()}


def keep_launcher_hash_suffix(worker, previous_worker):
    if worker == previous_worker:
        return worker
    # The launcher LZO block shares the final two worker hash characters
    # with the model hash. Append a trailer beyond the ELF load segments so
    # the compressed back-reference still expands to the original bytes.
    suffix = digest(previous_worker)[-2:]
    prefix = worker + b"M5PK"
    prefix_hash = hashlib.sha256(prefix)
    for nonce in range(65536):
        trailer = struct.pack("<I", nonce)
        candidate_hash = prefix_hash.copy()
        candidate_hash.update(trailer)
        if candidate_hash.hexdigest().endswith(suffix):
            return prefix + trailer
    raise RuntimeError("Could not preserve the previous launcher hash suffix")


def verified_rootfs(archive, archive_sha256, loader, worker, weights, work, verify_with=None):
    check(digest(archive.read_bytes()) == archive_sha256.lower(),
          "Verified parent archive digest differs from the supplied SHA-256")
    with zipfile.ZipFile(archive) as parent:
        report = json.loads(parent.read("evidence/build.json"))
        raw = parent.read("card/DCOLYMP/E1479999.BIN")
        check(report["stock_sha256"] == STOCK_UPDATER
              and digest(raw) == report["candidate_sha256"],
              "Parent updater or stock baseline differs from its receipt")
        old_loader = parent.read("evidence/startup.sh")
        old_worker = parent.read("card/OM3MOD/SR/M5PLAY.BIN")
        check(digest(old_loader) == report["loader_sha256"]
              and digest(old_worker) == report["worker_sha256"]
              and parent.read("card/OM3MOD/SR/M5MODEL.BIN") == weights,
              "Parent A53 files differ from the receipt or current model")
    body, _, _ = layout(raw)
    size = struct.unpack_from("<Q", body, SQUASHFS + 40)[0]
    check(0 < size <= SLOT, "Parent root filesystem has an invalid length")
    rootfs = bytes(body[SQUASHFS:SQUASHFS + size])
    check(rootfs[:4] == b"hsqs" and digest(rootfs) == report["rootfs_sha256"],
          "Parent root filesystem differs from its verified build receipt")
    if loader == old_loader and worker == old_worker:
        return rootfs
    check(verify_with is not None, "Different A53 worker needs a root filesystem rebuild or verification")
    old_hash, new_hash = (digest(payload).encode("ascii") for payload in (old_worker, worker))
    check(old_loader.count(old_hash) == 2 and old_loader.replace(old_hash, new_hash) == loader,
          "Launcher changes other than its worker hash require a full rebuild")
    check(rootfs.count(old_hash) == 1 and new_hash not in rootfs,
          "Parent filesystem does not hold a single literal of the previous hash")

    # Keep the original compression layout and update only the equal-length
    # literal. Require an independent reader to decode the entire image and
    # verify the new launcher and all other file contents before use.
    previous = work/"parent.squashfs"
    changed = work/"worker-hash.squashfs"
    previous.write_bytes(rootfs)
    rootfs = rootfs.replace(old_hash, new_hash)
    changed.write_bytes(rootfs)

    def read_7zip(command, path, *options):
        return subprocess.run([str(verify_with.resolve()), command, str(path.resolve()), *options],
                              check=True, capture_output=True).stdout

    hook = HOOK.decode("ascii")
    check(read_7zip("x", previous, "-so", hook) == old_loader
          and read_7zip("x", changed, "-so", hook) == loader,
          "7-Zip did not read back the expected launcher bytes")
    other = "-x!" + hook
    original_payload = read_7zip("x", previous, "-so", other)
    check(read_7zip("l", previous, "-ba", "-slt") == read_7zip("l", changed, "-ba", "-slt")
          and len(original_payload) > 1_000_000
          and original_payload == read_7zip("x", changed, "-so", other),
          "7-Zip found a change to the filesystem listing or other files")
    read_7zip("t", changed)
    return rootfs


def package(args):
    raw = args.stock.read_bytes()
    check(digest(raw) == STOCK_UPDATER, "Expected the exact E147 1.1 stock updater")
    check(not args.verify_hash_update_with or args.reuse_rootfs,
          "Hash update verification requires a verified parent archive")
    check(not args.work.exists(), "Work directory already exists; keep prior evidence intact")
    args.work.mkdir(parents=True)
    os.environ.setdefault("ZIG_GLOBAL_CACHE_DIR", str((args.work/"zig-global-cache").resolve()))
    os.environ.setdefault("ZIG_LOCAL_CACHE_DIR", str((args.work/"zig-local-cache").resolve()))
    if sys.platform == "win32":
        bash = shutil.which("bash")
        if bash:
            msys_bin = Path(bash).resolve().parent.parent/"usr"/"bin"
            os.environ["PATH"] = str(msys_bin) + os.pathsep + os.environ["PATH"]
    main = stock_main(raw)
    main_path = args.work/"stock-main.bin"
    main_path.write_bytes(main)

    assembly = args.work/"assembly"
    config_path = assemble_enhance(assembly, main_path)
    image_dir = args.work/"image"
    run(sys.executable, HERE/"build_image.py", "--parent", main_path,
        "--config", config_path, "--out", image_dir)
    new_main = (image_dir/"main.bin").read_bytes()
    image_report = json.loads((image_dir/"image.json").read_text(encoding="utf-8"))
    check(image_report["parent_sha256"] == digest(main) and
          image_report["main_sha256"] == digest(new_main), "Main image report differs from bytes")
    check(any(section["name"] == "trace" for section in image_report["sections"]),
          "Trace section is missing")

    worker_dir = args.work/"worker"
    run(sys.executable, HERE/"build_m5_jpeg.py", "--graph", args.graph,
        "--playback-service", "--platform", "arm", "--out", worker_dir)
    worker_path = worker_dir/"M5PLAY.BIN"
    original_worker = worker_path.read_bytes()
    worker = original_worker
    if args.verify_hash_update_with:
        parent, expected_sha256 = args.reuse_rootfs
        check(digest(Path(parent).read_bytes()) == expected_sha256.lower(),
              "Verified parent archive digest differs from the supplied SHA-256")
        with zipfile.ZipFile(parent) as archive:
            previous_worker = archive.read("card/OM3MOD/SR/M5PLAY.BIN")
        worker = keep_launcher_hash_suffix(worker, previous_worker)
        if worker != original_worker:
            worker_path.write_bytes(worker)
    weights = args.weights.read_bytes()
    arm_report_path = args.work/"arm.json"
    run(sys.executable, HERE/"test_m5_trim_service.py", "--worker", worker_path,
        "--weights", args.weights, "--fixture", args.fixture, "--report", arm_report_path)
    arm = json.loads(arm_report_path.read_text(encoding="utf-8"))
    check(arm["worker_sha256"] == digest(worker) and arm["weights_sha256"] == digest(weights)
          and arm["bytes"] == 153600 and arm["max_byte_error"] == 0
          and arm["worker_polls_before_mailbox_claim"] == 3 and arm["profile_reported_all_stages"],
          "Source-built ARM worker failed byte-identical replay")

    body, _, _ = layout(raw)
    original_size = struct.unpack_from("<Q", body, SQUASHFS + 40)[0]
    original = bytes(body[SQUASHFS:SQUASHFS + original_size])
    check(0 < original_size <= SLOT and original[:4] == b"hsqs", "Stock root filesystem not found")
    mkfs = struct.unpack_from("<I", original, 8)[0]
    loader = (HERE/"m5_playback_start.sh").read_text(encoding="utf-8")
    check(loader.count("@WORKER@") == 2 and loader.count("@MODEL@") == 1,
          "Startup hash placeholders changed")
    loader = loader.replace("@WORKER@", digest(worker)).replace("@MODEL@", digest(weights)).encode()
    rootfs_work = args.work/"rootfs"
    rootfs_work.mkdir()
    if args.reuse_rootfs:
        parent, parent_sha256 = args.reuse_rootfs
        rootfs = verified_rootfs(Path(parent), parent_sha256, loader, worker, weights,
                                 rootfs_work, args.verify_hash_update_with)
        (rootfs_work/"candidate.squashfs").write_bytes(rootfs)
    else:
        rootfs = rebuild(original, loader, args.tools.resolve(), rootfs_work, mkfs)
    with_rootfs = compose(raw, raw, rootfs, original)
    candidate = replace_main(with_rootfs, main, new_main)
    check(digest(candidate) != digest(raw), "Candidate unexpectedly equals stock")
    check(patch.decode(patch.parse(candidate)[0]["enc"]) == new_main,
          "Candidate does not contain the source-built main block")
    candidate_body, _, _ = layout(candidate)
    check(candidate_body[SQUASHFS:SQUASHFS + SLOT] == rootfs.ljust(SLOT, b"\0"),
          "Candidate does not contain the source-built root filesystem")
    report = {"status": "local-build", "stock_sha256": digest(raw),
              "candidate_sha256": digest(candidate), "main_sha256": digest(new_main),
              "worker_sha256": digest(worker), "weights_sha256": digest(weights),
              "loader_sha256": digest(loader), "rootfs_sha256": digest(rootfs),
              "stock_restore_sha256": digest(raw), "arm_test": arm,
              "source_sections": image_report["sections"]}
    if args.reuse_rootfs:
        report["rootfs_parent_archive_sha256"] = parent_sha256.lower()
        if args.verify_hash_update_with:
            report["rootfs_validation"] = "Worker-hash literal update checked by independent SquashFS reader"
    if worker != original_worker:
        report["worker_unpadded_sha256"] = digest(original_worker)
        report["worker_elf_trailer_bytes"] = len(worker) - len(original_worker)
    (args.work/"testpack-build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not args.evidence:
        print("Source candidate validated locally; no install archive written without replay evidence")
        return
    replay_files = require_evidence(args.evidence, digest(new_main))
    args.out.mkdir(parents=True, exist_ok=True)
    archive = args.out/f"om3-m5-enhance-TEST-{digest(candidate)[:12]}.zip"
    check(not archive.exists(), "Archive already exists")
    files = {
        "README.md": (HERE/"M5_TESTPACK_README.md").read_bytes(),
        "card/DCOLYMP/E1479999.BIN": candidate,
        "card/OM3MOD/SR/M5ON.TXT": b"OM3M5-PLAY-1\n",
        "card/OM3MOD/SR/M5PLAY.BIN": worker,
        "card/OM3MOD/SR/M5MODEL.BIN": weights,
        "AIMET-LICENSE.md": args.aimet_license.read_bytes(),
        "restore/DCOLYMP/E1479999.BIN": raw,
        "evidence/build.json": (json.dumps(report, indent=2) + "\n").encode(),
        "evidence/arm.json": arm_report_path.read_bytes(),
        "evidence/startup.sh": loader,
        **replay_files,
    }
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=4) as zipout:
        for name, content in files.items():
            zipout.writestr(name, content)
        zipout.writestr("SHA256SUMS", "".join(f"{digest(content)}  {name}\n"
                                              for name, content in sorted(files.items())))
    print(f"{archive} SHA-256 {digest(archive.read_bytes())}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("stock", "graph", "weights", "fixture", "tools", "work", "out", "aimet-license"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--evidence", type=Path, help="Directory with the verified replay reports")
    parser.add_argument("--reuse-rootfs", nargs=2, metavar=("ARCHIVE", "SHA256"),
                        help="Reuse an independently verified parent with identical A53 payloads")
    parser.add_argument("--verify-hash-update-with", type=Path, metavar="7Z",
                        help="Independently verify a hash-only launcher update in a reused parent")
    package(parser.parse_args())


if __name__ == "__main__":
    main()
