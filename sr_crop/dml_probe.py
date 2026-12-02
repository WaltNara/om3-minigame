"""Build the E147 one-shot DML capture overlay or decode its returned snapshot."""

import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import zipfile

from package_m5_playback import MAIN_BASE, TOOL, assemble_blob
from package_m5_sd import STOCK_UPDATER, check, digest
from package_m5_testpack import replace_main, stock_main

HERE = Path(__file__).resolve().parent
PARENT_PHASE = {
    "c559a83b02a864fe4b120ff2b7fedf7ff38007bd6c355545687be64d2f2010ee": 0x60F94E2C,
    "73ee6408b756812426ab88e7ec57eebed7049a0ff278909a54b3a3c2530400ed": 0x60F94E2C,
    "c82146d10671abbb27f3364086e2e82b8981a26f1ee08068ef5dde23ae714117": 0x60F94E58,
    "4e322468d78e696b6528e78eda340c2d0327ce6d2922a308828847d421558c4c": 0x60F94ECC,
}
PROBE = 0x60F96800
START = 0x6082BB45
COMPLETE = 0x6082BC1C
GROUP0_WRITER_CALL = 0x6082BB6A
GROUP_WRITER_CALL = 0x6082BB78
SAVE = 0x60D6A383
GROUPS = [520, 696, 1224, 52, 832, 416, 4, 48]
WORK_BASE = 0x94A12A00
WEIGHTS_BASE = 0x9511CA00
DENSE_GUARD = 128
DENSE_ROW = 14080
DENSE_ROWS = 15
ZERO_WEIGHTS_BYTES = 0x50080
TRAINED_PLANE_OFFSET = 0x5000
M5_WEIGHTS = "425c028035895fb722382e838159e547cf16ad6be2541f85d1caad3e6d05bcfd"
PARENT_ARCHIVES = {
    "21ed709b7f85a8e84be9ea5934e009e94b3f3c36cefce561129c3be0126a13c7",
    "4df38fdc8296d93bfabc172b2098dfe6866e6fd6e805053e0eb76173cef7f058",
}


def read_map(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if (report["kind"] != "E147 stock DML driver register map"
            or report["groupLengths"] != GROUPS or report["arithmeticEmulated"]):
        raise ValueError("Expected an E147 register map from the native driver replay")
    registers = report["registers"]
    previous = -1
    for register, (group, offset) in registers:
        if (not previous < register < 0x2000 or register % 4
                or not 0 <= group < len(GROUPS)
                or not 0 <= offset < GROUPS[group] or offset % 4):
            raise ValueError("Invalid E147 register or descriptor offset")
        previous = register
    if len(registers) != 948 or dict(registers).get(0x1118) != [1, 688]:
        raise ValueError("E147 register map is missing stock driver fields")
    return registers


def decode(data, registers):
    if len(data) != 48 + sum(GROUPS) or data[:4] != b"DML1":
        raise ValueError("Wrong DML capture size or signature")
    state, groups, irq, *sizes = struct.unpack_from("<11I", data, 4)
    if state != 2 or groups & ~0xff or not irq & 0x4000 or sizes != GROUPS:
        raise ValueError("Expected a complete E147 DML job")
    offsets = [48 + sum(GROUPS[:g]) for g in range(len(GROUPS))]
    values = {f"{register:#06x}": f"{struct.unpack_from('<I', data, offsets[group]+offset)[0]:#010x}"
              for register, (group, offset) in registers if groups & (1 << group)}
    return {"kind": "E147 captured stock DML request", "completion_status": f"{irq:#010x}",
            "present_groups": [g for g in range(len(GROUPS)) if groups & (1 << g)],
            "register_values": values}


def stock_feature_maps(values):
    """Read the documented E147 detector schedule from a register image."""
    stages = []
    for index in range(9):
        base = 0x400 + index * 0x100
        feature_output = values[base + 0x44] << 4
        weights = values[base + 0x34] << 4
        parameters = values[base + 0x38] << 4
        feature_input = values[base + 0x20] << 4 if index else values[0x24] << 4
        encoded_size = values[base + 0x6C]
        width, height = encoded_size & 0xffff, encoded_size >> 16
        row_bytes = values[base + 0x4C] << 4
        input_y, input_c = values[0x24] << 4, values[0x30] << 4
        fixed_replacement = (index == 8 and input_y == input_c
                             and input_y - weights in (0, TRAINED_PLANE_OFFSET)
                             and 0xA0000000 <= weights < 0xB8000000 and parameters == 0x95A0F080)
        if (not WORK_BASE <= feature_output < WEIGHTS_BASE
                or (not fixed_replacement and not WEIGHTS_BASE <= weights < parameters < WEIGHTS_BASE + 0x8F3000)
                or not 0 < width <= 640 or not 0 < height <= 480
                or not width <= row_bytes <= 32768):
            raise ValueError(f"Stage {index} does not match the stock detector layout")
        if stages:
            previous = stages[-1]
            if (feature_input != previous["output"]
                    or feature_output != feature_input + previous["output_span_bytes"]):
                raise ValueError(f"Stage {index} does not continue the stock feature-map chain")
        stages.append({"stage": index, "input": feature_input, "output": feature_output,
                       "width": width, "height": height, "row_bytes": row_bytes,
                       "output_span_bytes": row_bytes * height,
                       "weights": weights, "parameters": parameters})
    last = stages[-1]
    if (values[0xD20] << 4 != last["output"]
            or values[0x1104] << 4 != last["output"]
            or values[0x110C] << 4 != last["row_bytes"]):
        raise ValueError("Terminal feature map does not match the stock detector head")
    return {"feature_maps": stages, "confirmed_adjacent_spans": len(stages)-1,
            "last_map_span_inferred": True,
            "detector_output": values[0x1118] << 4,
            "detector_records_per_class": values[0x111C]}


def stock_schedule(report):
    template = report["stockTemplate"]
    if template["source"] != "E147 native table builder":
        raise ValueError("Expected the E147 native-builder replay")
    values = dict(template["registers"])
    provenance = {entry["register"]: entry for entry in template["pointers"]}
    for index in range(9):
        base = 0x400 + index * 0x100
        for register, expected in ((base+0x34, WEIGHTS_BASE), (base+0x38, WEIGHTS_BASE),
                                   (base+0x44, WORK_BASE)):
            entry = provenance[register]
            if entry["base"] != expected or entry["address"] != values[register] << 4:
                raise ValueError(f"Unexpected pointer provenance for {register:#x}")
    return stock_feature_maps(values)


def plan_readback(report, buffer_address, capacity):
    """Plan address changes for a future stock-job readback in allocated DRAM."""
    schedule = stock_schedule(report)
    template = report["stockTemplate"]
    values = dict(template["registers"])
    last = schedule["feature_maps"][-1]
    needed = last["output_span_bytes"]
    end = buffer_address + needed
    if (buffer_address % 128 or capacity < needed
            or not 0xA0000000 <= buffer_address < end <= 0xB8000000):
        raise ValueError("Expected a 128-byte-aligned buffer with enough E147 DRAM capacity")
    frame_bytes = template["width"] * template["height"]
    detector_bytes = 9 * schedule["detector_records_per_class"] * 16
    for start, length in ((values[0x24] << 4, frame_bytes), (values[0x30] << 4, frame_bytes),
                          (schedule["detector_output"], detector_bytes)):
        if buffer_address < start + length and start < end:
            raise ValueError("The proposed buffer overlaps a live stock input or detector output")
    original = last["output"] >> 4
    references = sorted(register for register, value in values.items() if value == original)
    if references != [0xC44, 0xD20, 0x1104]:
        raise ValueError("The terminal feature map has an unexpected set of references")
    mapping = dict(report["registers"])
    writes = []
    for register in references:
        group, byte_offset = mapping[register]
        writes.append({"register": f"{register:#06x}", "request_group": group,
                       "request_byte_offset": byte_offset, "before": f"{original:#010x}",
                       "after": f"{buffer_address >> 4:#010x}"})
    return {"kind": "offline DML readback plan", "buffer_address": f"{buffer_address:#010x}",
            "estimated_bytes": needed, "requires_verified_dma_buffer": True,
            "request_word_updates": writes}


def inspect_dense(data):
    size = DENSE_GUARD*2 + DENSE_ROW*DENSE_ROWS
    if len(data) != size:
        raise ValueError(f"Expected a {size}-byte M5DENSE.BIN")
    poison = 0xa5
    guard = bytes([poison])*DENSE_GUARD
    changed = [sum(byte != poison for byte in data[start:start+DENSE_ROW])
               for start in range(DENSE_GUARD, size-DENSE_GUARD, DENSE_ROW)]
    return {"guards_intact": data[:DENSE_GUARD] == data[-DENSE_GUARD:] == guard,
            "changed_bytes_by_row": changed,
            "all_rows_written": all(changed),
            "tensor_bytes": DENSE_ROW*DENSE_ROWS}


def decode_human_dense(data):
    """Extract the E147 Human detector's terminal map, without scaling it."""
    layout = inspect_dense(data)
    if not layout["guards_intact"] or not layout["all_rows_written"]:
        raise ValueError("The capture has a damaged guard or an unwritten row")
    groups, columns, lanes = 10, 15, 25
    group_stride = DENSE_ROW // groups
    column_stride = 32 * 2
    group_write = 16 * column_stride
    guard = bytes([0xa5]) * (group_stride - group_write)
    tensor = bytearray(columns * DENSE_ROWS * groups * lanes * 2)
    for row in range(DENSE_ROWS):
        for group in range(groups):
            start = DENSE_GUARD + row * DENSE_ROW + group * group_stride
            block = data[start:start+group_stride]
            if block[group_write:] != guard or any(block[columns*column_stride:group_write]):
                raise ValueError(f"Unexpected DML column or group padding at row {row}, group {group}")
            for column in range(columns):
                sample = column * column_stride
                end = sample + lanes * 2
                if any(block[end:sample+column_stride]):
                    raise ValueError(f"Unexpected DML lane padding at row {row}, group {group}, column {column}")
                dst = ((row * columns + column) * groups + group) * lanes * 2
                tensor[dst:dst+lanes*2] = block[sample:end]
    values = [value for (value,) in struct.iter_unpack("<h", tensor)]
    return {
        "kind": "E147 Human detector terminal map",
        "shape_y_x_group_lane": [DENSE_ROWS, columns, groups, lanes],
        "sample_interpretation": "signed 16-bit little-endian, unscaled",
        "row_stride_bytes": DENSE_ROW,
        "group_stride_bytes": group_stride,
        "written_bytes_per_group": group_write,
        "sample_min": min(values),
        "sample_max": max(values),
        "tensor_sha256": digest(tensor),
    }, tensor


def compare_dense(stock, zero, repeat, labels=("stock", "zero")):
    """Compare a baseline, intervention and baseline repeat with the same input."""
    baseline, intervention = labels
    captures = {baseline: stock, intervention: zero, "repeat": repeat}
    for name, capture in captures.items():
        layout = inspect_dense(capture)
        if not layout["guards_intact"] or not layout["all_rows_written"]:
            raise ValueError(f"{name} capture has a damaged guard or an unwritten row")
    stock, zero, repeat = (capture[DENSE_GUARD:-DENSE_GUARD] for capture in captures.values())
    changed = [sum(a != b for a, b in zip(stock[start:start+DENSE_ROW],
                                         zero[start:start+DENSE_ROW]))
               for start in range(0, len(stock), DENSE_ROW)]
    return {f"{baseline}_repeat_identical": stock == repeat,
            f"{intervention}_differs_from_{baseline}": any(changed),
            "changed_bytes_by_row": changed,
            "tensor_sha256": {name: digest(tensor) for name, tensor in
                              ((baseline, stock), (intervention, zero), ("repeat", repeat))}}


def verify_fixed_descriptors(snapshots, config, replacement_trials=False):
    if not config.get("fixedInput"):
        raise ValueError("Expected a fixed-input probe build")
    bank = (config["entries"]["dml_zero_weights"] + 0x40000000) >> 4
    plane = bank + (config.get("fixedPlaneOffset", 0) >> 4)
    values = [(0x24, (0, 0)), (0x28, (0, 4)), (0x30, (0, 12)), (0x34, (0, 16)),
              (0x74, (0, 48)), (0x78, (0, 52)), (0xc34, (1, 436)),
              (0xc38, (1, 440))]
    normalized = []
    for index, snapshot in enumerate(snapshots):
        registers = decode(snapshot, values)["register_values"]
        programmed = [int(registers[f"{reg:#06x}"], 16) for reg, _ in values]
        if programmed != [plane, 40, plane, 40, 640, 480,
                          bank if replacement_trials or index == 1 else 0x0959be20, 0x095a0f08]:
            raise ValueError("Capture does not match the fixed input and selected weight bank")
        before = bytearray(snapshot[48:])
        struct.pack_into("<I", before, GROUPS[0]+436, 0x0959be20)
        normalized.append(snapshot[8:12]+before)
    if normalized[0] != normalized[1] or normalized[0] != normalized[2]:
        raise ValueError("The fixed captures changed fields other than the weight pointer")
    return digest(bytes(640*480*2))


def inspect_status(data):
    if len(data) not in (36, 44):
        raise ValueError("Expected a complete E147 DML status record")
    magic, version, mode, state, irq, seen, mismatch, request, writes = struct.unpack_from("<4s8I", data)
    if (magic != b"DMLS" or (version,len(data)) not in ((1,36),(2,44))
            or mode not in (1, 2, 5, 6, 12, 20) or state > 3 or writes not in (0, 1, 3)):
        raise ValueError("Invalid DML probe status")
    stage = {
        0: "waiting for a matching request" if state == 0 else "matched request",
        1: "different request object", 2: "different terminal feature-map layout",
        3: "different stock weight or parameter addresses", 4: "different input or output geometry",
    }
    timing = {}
    if version == 2 and state >= 2:
        start, finish = struct.unpack_from("<II", data, 36)
        timing["request_to_irq_us"] = (start - finish) & 0x7fffffff
    return {**timing, "mode": mode, "state": ("armed", "waiting for completion", "completed", "saved")[state],
            "completion_irq": hex(irq), "requests_seen": seen, "matching_detail": stage.get(mismatch, "unknown"),
            "last_request_address": hex(request), "request_dump_saved": bool(writes & 1),
            "tensor_dump_saved": bool(writes & 2)}


def trained_trial(weights):
    raw = weights.read_bytes()
    if digest(raw) != M5_WEIGHTS:
        raise ValueError("Expected the verified folded SESR-M5 weight file")
    # First 16→16 3×3 kernel in the generated graph. Use the trained values
    # as a controlled perturbation of the stock detector's weight bank.
    values = struct.unpack_from("<2304f", raw, 1280*4)
    scale = max(map(abs, values))/127
    payload = struct.pack("<2304b", *(round(value/scale) for value in values))
    return payload, {"sourceSha256": M5_WEIGHTS, "floatOffset": 1280,
                     "trialLayout": "OIHW int8 at start of replacement bank",
                     "perTensorScale": scale, "sha256": digest(payload)}


def assemble_job(output):
    output.mkdir(parents=True, exist_ok=False)
    blob = assemble_blob(output, "dml_job.s", "dml-job", PROBE, "dml_job_submit",
                         {"dml_start": 0x6082BB17})
    symbols = subprocess.check_output([TOOL/"binutils/nm-new.exe", blob.with_suffix(".elf")], text=True)
    entries = {name: int(address, 16) for address, name in
               re.findall(r"^([a-f0-9]+) T (dml_job_\w+)$", symbols, re.M)}
    if not blob.stat().st_size or blob.stat().st_size > 0x400:
        raise ValueError("DML job runner exceeds replay code slot")
    report = {"address": PROBE, "blob": blob.name, "bytes": blob.stat().st_size,
              "sha256": digest(blob.read_bytes()), "contextBytes": 56, "entries": entries}
    (output/"job.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


def playback_config(parent_config, build_dir, output):
    """Compose the expected patch bytes for replaying the overlaid image."""
    import os
    base = json.loads(parent_config.read_bytes())
    capture = json.loads((build_dir/"capture.json").read_bytes())
    manifest = json.loads((build_dir/"image/image.json").read_bytes())
    if (digest((parent_config.parent/"image/main.bin").read_bytes()) != manifest["parent_sha256"]
            or digest((build_dir/"image/main.bin").read_bytes()) != manifest["main_sha256"]
            or base["enhancePhaseAddress"] != capture["enhancePhaseAddress"]):
        raise ValueError("Replay config and main image have different parents")
    by_address = {entry["address"]:entry for entry in base["patches"]}
    for patch in capture["patches"]:
        prior = by_address.get(patch["address"])
        if prior is None:
            base["patches"].append(patch)
        elif prior["bytes"] == patch["expected"]:
            prior["bytes"] = patch["bytes"]
        else:
            raise ValueError("Unexpected bytes at an overlapping playback patch")
    for name in ("bridge","worker","ui","submit","adapter","trace","asyncSave"):
        base[name] = os.path.relpath(parent_config.parent/base[name], output.parent)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(base, handle, indent=2)


def build(parent, output, dense_readback=False, trained_weights=None, matrix_input=None):
    original = parent.read_bytes()
    phase = PARENT_PHASE.get(sha256(original).hexdigest())
    if phase is None:
        raise ValueError("Expected a verified E147 Enhance main block")
    previous_call = original[SAVE-MAIN_BASE:SAVE-MAIN_BASE+7]
    if previous_call[0] != 0xdd or previous_call[5:] != b"\xf0\x34":
        raise ValueError("Unexpected operation-25 call frame")
    previous_operation = SAVE + struct.unpack_from("<i", previous_call, 1)[0]
    if trained_weights and not dense_readback:
        raise ValueError("The trained-weight experiment requires --dense-readback")
    if matrix_input and not trained_weights:
        raise ValueError("--matrix-input requires --trained-weights")
    if matrix_input:
        from dml_matrix import calibration
        payload, rows, dots, metadata = calibration(trained_weights, matrix_input)
        trial = payload, metadata
    else:
        trial = trained_trial(trained_weights) if trained_weights else None
    flags = ["--defsym", "dense_readback=1"] if dense_readback else []
    if trial:
        flags += ["--defsym", "trained_probe=1"]
    if matrix_input:
        flags += ["--defsym", "matrix_probe=1"]
    output.mkdir(parents=True, exist_ok=False)
    blob = assemble_blob(output, "dml_capture.s", "dml-capture", PROBE, "dml_capture_start", {
        "dml_start_continue": START+9, "dml_complete_continue": COMPLETE+6,
        "previous_operation": previous_operation, "enhance_phase": phase, "trace_fopen": 0x608D4D22,
        "trace_fwrite": 0x608D4DA9, "trace_fclose": 0x608D4D2B,
        "dml_group0_writer": 0x6082BC5C, "dml_group0_continue": GROUP0_WRITER_CALL+5,
        "dml_group1_writer": 0x6082C151, "dml_group1_continue": GROUP_WRITER_CALL+5,
    }, flags)
    symbols = subprocess.check_output([TOOL/"binutils/nm-new.exe", blob.with_suffix(".elf")], text=True)
    entries = {name: int(address, 16) for address, name in
               re.findall(r"^([a-f0-9]+) T (dml_\w+)$", symbols, re.M)}

    def jump(site, entry, expected):
        payload = b"\xdc" + struct.pack("<i", entries[entry]-site)
        payload += b"\xcb" * (len(bytes.fromhex(expected))-len(payload))
        return {"address": site, "expected": expected, "bytes": payload.hex()}

    config = {"dmlCaptureAddress": PROBE, "dmlCapture": blob.name, "entries": entries,
              "enhancePhaseAddress": phase, "denseReadback": dense_readback, "fixedInput": dense_readback,
              "patches": [
                  jump(START, "dml_capture_start", "f80224fcce00000008"),
                  jump(COMPLETE, "dml_capture_complete", "fccc00000008"),
                  {"address": SAVE, "expected": previous_call.hex(),
                   "bytes": (b"\xdd"+struct.pack("<i", entries["dml_capture_save"]-SAVE)+b"\xf0\x34").hex()},
              ]}
    if trial:
        payload, metadata = trial
        offset = entries["dml_trained_payload"] - PROBE
        data = bytearray(blob.read_bytes())
        if (data[offset:offset+len(payload)] != bytes(len(payload))
                or len(payload) > TRAINED_PLANE_OFFSET
                or ZERO_WEIGHTS_BYTES - TRAINED_PLANE_OFFSET < 640*480):
            raise ValueError("Trained payload overlaps the immutable zero input plane")
        data[offset:offset+len(payload)] = payload
        if matrix_input:
            offset = entries["dml_matrix_rows"] - PROBE
            if data[offset:offset+len(rows)] != bytes(len(rows)):
                raise ValueError("Unexpected matrix fixture slot")
            data[offset:offset+len(rows)] = rows
            matrix_plane = entries["dml_zero_weights"] + 0x40000000 + 0x18000
            if (offset + PROBE + 0x40000000 != matrix_plane + 11*22528
                    or entries["dml_matrix_rows"] + len(rows) > 0x6103f000):
                raise ValueError("Matrix fixture does not fit the pinned section")
            reference = dots.astype("<i8").tobytes()
            (output/"matrix-dots.i64").write_bytes(reference)
            config.update(matrixPlane=matrix_plane, matrixReferenceSha256=digest(reference), statusBytes=44)
        blob.write_bytes(data)
        config.update(trainedTrial=metadata, fixedPlaneOffset=TRAINED_PLANE_OFFSET)
    if dense_readback:
        dense = entries["dml_dense_data"]
        zero = entries["dml_zero_weights"]
        end = zero + ZERO_WEIGHTS_BYTES
        if (dense % 128 or zero % 128 or zero < dense + DENSE_GUARD*2 + DENSE_ROW*DENSE_ROWS
                or end > 0x6103F000):
            raise ValueError("Dense buffer does not fit in the pinned boot section")
        config["patches"].append(jump(GROUP_WRITER_CALL, "dml_readback_group1", "cdd9050000"))
        config["patches"].append(jump(GROUP0_WRITER_CALL, "dml_readback_group0", "cdf2000000"))
    spec = output/"capture.json"
    spec.write_text(json.dumps(config, indent=2)+"\n", encoding="utf-8")
    subprocess.run([sys.executable, HERE/"build_image.py", "--parent", parent, "--config", spec,
                    "--out", output/"image"], check=True)
    raw = (output/"image/main.bin").read_bytes()
    data_offset = entries["dml_capture_data"]-MAIN_BASE
    data = raw[data_offset:data_offset+48+sum(GROUPS)]
    if data != struct.pack("<4s11I", b"DML1", 0, 0, 0, *GROUPS) + bytes(sum(GROUPS)):
        raise ValueError("Capture data layout differs from the decoder")
    if dense_readback and raw[zero-MAIN_BASE:end-MAIN_BASE] != bytes(ZERO_WEIGHTS_BYTES):
        raise ValueError("The controlled DML weight test requires an all-zero bank")


def bundle(parent, build_dir, playback, output):
    parent_sha = digest(parent.read_bytes())
    check(parent_sha in PARENT_ARCHIVES, "Expected a verified E147 Enhance TEST archive")
    with zipfile.ZipFile(parent) as source:
        original = source.read("card/DCOLYMP/E1479999.BIN")
        restored = source.read("restore/DCOLYMP/E1479999.BIN")
        parent_report = json.loads(source.read("evidence/build.json"))
        parent_playback = json.loads(source.read("evidence/emulator.json"))
        files = {name: source.read(name) for name in (
            "card/OM3MOD/SR/M5ON.TXT", "card/OM3MOD/SR/M5MODEL.BIN",
            "card/OM3MOD/SR/M5PLAY.BIN", "AIMET-LICENSE.md")}
    old_main = stock_main(original)
    new_main = (build_dir/"image/main.bin").read_bytes()
    main_sha = digest(new_main)
    manifest = json.loads((build_dir/"image/image.json").read_bytes())
    check(digest(original) == parent_report["candidate_sha256"]
          and digest(restored) == STOCK_UPDATER
          and manifest["parent_sha256"] == parent_report["main_sha256"] == digest(old_main)
          and manifest["main_sha256"] == main_sha, "Main or updater does not match its receipt")

    patches = json.loads((build_dir/"image/patch.json").read_bytes())["patches"]
    reconstructed = bytearray(old_main)
    end = 0
    for entry in patches:
        offset = entry["offset"]
        before, after = (base64.b64decode(entry[field], validate=True) for field in ("old", "new"))
        check(entry["block"] == "main" and offset >= end and len(before) == len(after)
              and bool(before) and reconstructed[offset:offset+len(before)] == before,
              "Invalid or overlapping DML patches")
        end = offset + len(before)
        reconstructed[offset:end] = after
    check(reconstructed == new_main, "DML patches did not reconstruct the tested main block")

    for mode, regs in (("dense", [0xc44, 0xd20, 0x1104]), ("zero", [0xc34, 0xc44, 0xd20, 0x1104])):
        name = f"{mode}-replay.json"
        content = (build_dir/name).read_bytes()
        evidence = json.loads(content)["denseProbe"]
        check(evidence["mainSha256"] == main_sha and evidence["alteredRegisters"] == regs
              and evidence["zeroWeightsSelected"] == (mode == "zero")
              and all(evidence.get(key) is True for key in (
                  "ordinaryCropDidNotArm", "markerRequired", "unsupportedGeometryPassedThrough",
                  "completionRequired", "stockRequestPreserved", "guardedDumpRetried", "syntheticTensor")),
              f"DML {mode} replay lacks required evidence for this main block")
        files[f"evidence/{name}"] = content
    playback_data = playback.read_bytes()
    report = json.loads(playback_data)
    check(report["mainSha256"] == main_sha and all(report.get(key) is True for key in (
        "stockTrimUsesStockScaler", "originalBytesPreserved", "recorderWroteFile",
        "playbackSelectedCopy", "imagePoolCommit", "nativeBarClearedOnError")),
          "Disarmed DML overlay failed routine playback or used a different main")
    if parent_playback.get("nativeBarClearedOnSuccess"):
        check(report.get("nativeBarClearedOnSuccess") is True
              and report.get("lateProgressIgnored") is True
              and report["nativeBarWidths"] == parent_playback["nativeBarWidths"],
              "Disarmed DML overlay failed the Enhance progress replay")

    candidate = replace_main(original, old_main, new_main)
    updater_sha = digest(candidate)
    receipt = {"status": "DML hardware diagnostic", "main_sha256": main_sha,
               "updater_sha256": updater_sha, "parent_archive_sha256": parent_sha,
               "stock_restore_sha256": STOCK_UPDATER}
    files.update({
        "README.md": (HERE/"M5_DML_READBACK.md").read_bytes(),
        "card/DCOLYMP/E1479999.BIN": candidate,
        "probe-markers/stock-weights/OM3MOD/SR/DMLON.TXT": b"DML-STOCK\n",
        "probe-markers/zero-weights/OM3MOD/SR/DMLZERO.TXT": b"DML-ZERO\n",
        "restore/DCOLYMP/E1479999.BIN": restored,
        "evidence/image.json": (build_dir/"image/image.json").read_bytes(),
        "evidence/playback.json": playback_data,
        "evidence/build.json": (json.dumps(receipt, indent=2)+"\n").encode(),
    })
    output.mkdir(parents=True, exist_ok=True)
    archive = output/f"om3-m5-dml-readback-TEST-{updater_sha[:12]}.zip"
    with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=4) as target:
        for name, data in files.items():
            target.writestr(name, data)
        target.writestr("SHA256SUMS", "".join(f"{digest(data)}  {name}\n"
                                              for name, data in sorted(files.items())))
    with zipfile.ZipFile(archive) as target:
        for name, data in files.items():
            check(digest(target.read(name)) == digest(data), f"Archive readback failed for {name}")
    print(f"{archive} SHA-256 {digest(archive.read_bytes())}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    replay_parser = commands.add_parser("playback-config", help="Compose a replay config for the same patched image")
    for arg in ("parent_config", "build_dir", "output"):
        replay_parser.add_argument(arg, type=Path)
    build_parser = commands.add_parser("build")
    build_parser.add_argument("parent", type=Path)
    build_parser.add_argument("output", type=Path)
    build_parser.add_argument("--dense-readback", action="store_true")
    build_parser.add_argument("--trained-weights", type=Path, help="Add a verified SESR-M5 weight intervention")
    build_parser.add_argument("--matrix-input", type=Path, help="Build a known-input 16-bit trained convolution trial")
    job_parser = commands.add_parser("assemble-job", help="Build the standalone replay's native job runner")
    job_parser.add_argument("output", type=Path)
    bundle_parser = commands.add_parser("bundle")
    bundle_parser.add_argument("parent", type=Path)
    bundle_parser.add_argument("build", type=Path)
    bundle_parser.add_argument("playback", type=Path)
    bundle_parser.add_argument("out", type=Path)
    dense_parser = commands.add_parser("inspect-dense")
    dense_parser.add_argument("capture", type=Path)
    human_parser = commands.add_parser("decode-human-dense", help="Decode the padded E147 Human detector map")
    human_parser.add_argument("capture", type=Path)
    human_parser.add_argument("--out", type=Path, help="Write contiguous little-endian samples in Y, X, group, lane order")
    matrix_parser = commands.add_parser("check-matrix", help="Check the single-job trained camera response")
    matrix_parser.add_argument("build", type=Path)
    matrix_parser.add_argument("card_sr", type=Path)
    status_parser = commands.add_parser("inspect-status")
    status_parser.add_argument("capture", type=Path)
    compare_parser = commands.add_parser("compare-dense", help="Compare fixed-input stock, zero, and repeat dumps")
    for name in ("stock", "zero", "repeat"):
        compare_parser.add_argument(name, type=Path)
    compare_parser.add_argument("--fixed-descriptors", type=Path, nargs=3, metavar="REQUEST",
                                help="Matching request dumps in stock, zero, repeat order")
    compare_parser.add_argument("--capture-config", type=Path, help="capture.json from the probe build")
    sr_parser = commands.add_parser("compare-sr", help="Compare fixed-input zero → SESR-M5 → zero captures")
    sr_parser.add_argument("tensors", type=Path, nargs=3)
    sr_parser.add_argument("--requests", type=Path, nargs=3, required=True)
    sr_parser.add_argument("--status", type=Path, nargs=3, required=True)
    sr_parser.add_argument("--capture-config", type=Path, required=True)
    sr_parser.add_argument("--human-layout", action="store_true", help="Also compare unpacked detector samples")
    decode_parser = commands.add_parser("decode")
    decode_parser.add_argument("capture", type=Path)
    decode_parser.add_argument("register_map", type=Path)
    decode_parser.add_argument("--stock-layout", action="store_true",
                               help="Validate the stock detector's dense feature-map chain")
    schedule_parser = commands.add_parser("schedule")
    schedule_parser.add_argument("report", type=Path)
    plan_parser = commands.add_parser("plan-readback")
    plan_parser.add_argument("report", type=Path)
    plan_parser.add_argument("address", type=lambda value: int(value, 0))
    plan_parser.add_argument("capacity", type=lambda value: int(value, 0))
    args = parser.parse_args()
    if args.command == "playback-config":
        playback_config(args.parent_config, args.build_dir, args.output)
    elif args.command == "build":
        build(args.parent, args.output, args.dense_readback, args.trained_weights, args.matrix_input)
    elif args.command == "assemble-job":
        assemble_job(args.output)
    elif args.command == "bundle":
        bundle(args.parent, args.build, args.playback, args.out)
    elif args.command == "inspect-dense":
        print(json.dumps(inspect_dense(args.capture.read_bytes()), indent=2))
    elif args.command == "decode-human-dense":
        report, tensor = decode_human_dense(args.capture.read_bytes())
        if args.out is not None:
            with args.out.open("xb") as output:
                output.write(tensor)
        print(json.dumps(report, indent=2))
    elif args.command == "check-matrix":
        from dml_matrix import compare_camera_samples
        config = json.loads((args.build/"capture.json").read_bytes())
        reference = (args.build/"matrix-dots.i64").read_bytes()
        if digest(reference) != config["matrixReferenceSha256"]:
            raise ValueError("Matrix reference belongs to another build")
        status = inspect_status((args.card_sr/"M5DMLST.BIN").read_bytes())
        if (status["mode"] != 20 or status["state"] != "saved" or not status["tensor_dump_saved"]
                or not status["request_dump_saved"] or not int(status["completion_irq"], 16) & 0x4000):
            raise ValueError("Expected a completed matrix capture from this boot")
        bank = (config["entries"]["dml_zero_weights"] + 0x40000000) >> 4
        expected = {0xc20:config["matrixPlane"] >> 4, 0xc24:0x58, 0xc28:0x580,
                    0xc34:bank, 0xc38:0x095a0f08}
        fields = [(reg,(1,off)) for reg,off in zip(expected, (416,420,424,436,440))]
        values = decode((args.card_sr/"M5DML.BIN").read_bytes(), fields)["register_values"]
        if any(int(values[f"{reg:#06x}"], 16) != value for reg,value in expected.items()):
            raise ValueError("Matrix request differs from the compiled experiment")
        _, tensor = decode_human_dense((args.card_sr/"M5MAT.BIN").read_bytes())
        result = compare_camera_samples(tensor, reference)
        result["request_to_irq_us"] = status.get("request_to_irq_us")
        print(json.dumps(result, indent=2))
        if not result["all_matched"]:
            raise SystemExit(1)
    elif args.command == "inspect-status":
        print(json.dumps(inspect_status(args.capture.read_bytes()), indent=2))
    elif args.command == "compare-sr":
        config = json.loads(args.capture_config.read_bytes())
        if not config.get("trainedTrial"):
            parser.error("compare-sr requires a trained-weights probe config")
        for path, mode in zip(args.status, (6, 12, 6)):
            status = inspect_status(path.read_bytes())
            if status["mode"] != mode or status["state"] != "saved" or not status["tensor_dump_saved"]:
                raise ValueError(f"{path} does not record a completed run in the expected mode")
        input_sha = verify_fixed_descriptors([path.read_bytes() for path in args.requests],
                                              config, replacement_trials=True)
        captures = [path.read_bytes() for path in args.tensors]
        report = compare_dense(*captures, labels=("zero", "trained"))
        if args.human_layout:
            (baseline, zero), (intervention, trained), (repeat, repeated_zero) = map(decode_human_dense, captures)
            deltas = [abs(a - b) for (a,), (b,) in zip(struct.iter_unpack("<h", zero),
                                                     struct.iter_unpack("<h", trained))]
            report.update(zero_samples=baseline, trained_samples=intervention, repeat_samples=repeat,
                          zero_samples_repeat_identical=zero == repeated_zero,
                          changed_samples=sum(delta != 0 for delta in deltas),
                          max_absolute_sample_delta=max(deltas))
        report.update(fixed_input_sha256=input_sha, trained_trial=config["trainedTrial"])
        print(json.dumps(report, indent=2))
        if not report["zero_repeat_identical"] or not report["trained_differs_from_zero"]:
            raise SystemExit(1)
    elif args.command == "compare-dense":
        if bool(args.fixed_descriptors) != bool(args.capture_config):
            parser.error("--fixed-descriptors and --capture-config must be used together")
        report = compare_dense(*(path.read_bytes() for path in (args.stock, args.zero, args.repeat)))
        if args.fixed_descriptors:
            config = json.loads(args.capture_config.read_bytes())
            report["fixed_input_sha256"] = verify_fixed_descriptors(
                [path.read_bytes() for path in args.fixed_descriptors], config)
        print(json.dumps(report, indent=2))
        if not report["stock_repeat_identical"] or not report["zero_differs_from_stock"]:
            raise SystemExit(1)
    elif args.command == "schedule":
        print(json.dumps(stock_schedule(json.loads(args.report.read_text(encoding="utf-8"))), indent=2))
    elif args.command == "plan-readback":
        report = json.loads(args.report.read_text(encoding="utf-8"))
        print(json.dumps(plan_readback(report, args.address, args.capacity), indent=2))
    else:
        report = decode(args.capture.read_bytes(), read_map(args.register_map))
        if args.stock_layout:
            values = {int(register, 16): int(value, 16)
                      for register, value in report["register_values"].items()}
            report.update(stock_feature_maps(values))
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
