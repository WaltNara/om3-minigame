"""Adapt JPEG fixture bytes to packed image buffers for the Trim replay."""

import argparse
import os
import subprocess
import sys
import ctypes as ct
import hashlib
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image


class Frame(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("capacity", ct.c_size_t), ("pitch", ct.c_size_t),
                ("width", ct.c_uint), ("height", ct.c_uint)]


class TrimPlan(ct.Structure):
    _fields_ = [(name, ct.c_uint) for name in ("left", "top", "crop_width", "crop_height",
                                             "source_width", "source_height", "width", "height")] + [
        ("minimum_pitch", ct.c_size_t),
    ]


def frame(data, width):
    return Frame(data.ctypes.data, data.nbytes, data.strides[0], width, data.shape[0])


def check_exchange(lib, source, expected, plan, descriptors, model, backend=None, rejected=False):
    slot = bytearray(8192)
    address = ct.addressof((ct.c_uint8 * len(slot)).from_buffer(slot))
    output = bytearray(len(expected))
    sent = received = 0
    actions = []
    trace = []
    lib.m5_run_exchange.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_void_p]
    lib.m5_run_exchange.restype = ct.c_int
    callback_type = ct.CFUNCTYPE(ct.c_int, ct.c_void_p)

    def get(offset):
        return struct.unpack_from("<I", slot, offset)[0]

    def set_word(offset, value):
        struct.pack_into("<I", slot, offset, value)

    def submit(job, input_pitch):
        slot[60:108] = descriptors
        slot[60:68] = slot[84:92] = bytes(8)
        struct.pack_into("<4I", slot, 44, input_pitch, plan.minimum_pitch, len(source), len(expected))
        struct.pack_into("<3I", slot, 12, 0, 0, 0)
        set_word(4, job)

    @callback_type
    def reply(_):
        nonlocal sent, received
        seq, action, start, count = (get(offset) for offset in (16, 24, 28, 32))
        actions.append(action)
        trace.append([action, start, count])
        if action == 1 and 0 < count <= 4064 and start+count <= len(source):
            slot[128:128+count] = source[start:start+count]
            sent += count
        elif action == 2 and start == received and 0 < count <= 4064:
            output[start:start+count] = slot[128:128+count]
            received += count
        elif action not in (3, 4):
            return 0
        set_word(20, seq)
        return 1

    @callback_type
    def cancel_before_input(_):
        set_word(12, get(4))
        return 1

    def run(callback):
        if backend is not None:
            return lib.m5_run_exchange_with_backend(address, None, 0, ct.cast(callback, ct.c_void_p),
                                                     None, None, ct.byref(backend))
        return lib.m5_run_exchange(address, model.ctypes.data, model.size, ct.cast(callback, ct.c_void_p), None)

    input_pitch = 2 * ((plan.source_width + 63) & ~63)
    submit(1, input_pitch)
    assert run(cancel_before_input) == 0 and get(108) == 1 and get(8) == 0
    submit(2, input_pitch-2)
    assert run(reply) == 0 and actions == [4] and get(108) == 2
    actions.clear()
    trace.clear()
    submit(3, input_pitch)
    assert run(reply) == (0 if rejected else 1) and get(108) == 3 and get(8) == 0
    if rejected:
        assert actions[-1] == 4 and 3 not in actions and 0 < received < len(expected)
        return trace, bytes(output)
    assert actions.count(1) > 1 and actions.count(2) > 1 and actions[-1] == 3
    bands = (plan.crop_height + 109) // 110
    first = min(max(0, plan.top - 9), plan.source_height - 128)
    last = min(max(0, plan.top + (bands - 1) * 110 - 9), plan.source_height - 128)
    assert sent == (last - first + 128) * input_pitch
    assert received == len(expected)
    if backend is None:
        assert output == expected
    return trace, bytes(output)


def playback_library(library):
    lib = ct.CDLL(str(library.resolve()))
    lib.m5_plan_trim.argtypes = [ct.c_char_p, ct.c_char_p, ct.POINTER(TrimPlan)]
    lib.m5_plan_trim.restype = ct.c_int
    lib.m5_render_trim.argtypes = [ct.POINTER(TrimPlan), ct.POINTER(Frame), ct.POINTER(Frame),
                                 ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.c_void_p]
    lib.m5_render_trim.restype = ct.c_int
    return lib


def packed_photo(path, width, height):
    with Image.open(path) as jpeg:
        assert jpeg.size == (width, height)
        ycc = np.asarray(jpeg.convert("YCbCr"), dtype=np.uint16)
    pairs = np.empty((height, width//2, 4), np.uint8)
    pairs[..., 0] = ycc[:, ::2, 0]
    pairs[..., 2] = ycc[:, 1::2, 0]
    pairs[..., 1::2] = (ycc[:, ::2, 1:] + ycc[:, 1::2, 1:] + 1) // 2
    return pairs


def full_photo(out, library, weights, photo):
    lib = playback_library(library)
    width, height = 5184, 3888
    left, top, crop_w, crop_h = 2304, 1500, 2560, 1920
    source_desc = struct.pack('<2I8H', 0, 0, 0, width, height, left+crop_w//2,
                              top+crop_h//2, crop_w, crop_h, 0)
    dest_desc = struct.pack('<2I8H', 0, 0, 0x0c02, crop_w, crop_h, crop_w//2,
                            crop_h//2, crop_w, crop_h, 0)
    plan = TrimPlan()
    assert lib.m5_plan_trim(source_desc, dest_desc, ct.byref(plan)) == 1
    assert (plan.left, plan.top, plan.width, plan.height) == (left, top, 5120, 3840)
    pixels = packed_photo(photo, width, height)
    reference = np.zeros((plan.height, plan.minimum_pitch), dtype=np.uint8)
    model = np.fromfile(weights, dtype='<f4')
    src, dst = frame(pixels, width), frame(reference, plan.width)
    assert lib.m5_render_trim(ct.byref(plan), src, dst, model.ctypes.data, model.size, None, None) == 1
    trace, _ = check_exchange(lib, pixels.tobytes(), reference.tobytes(), plan, source_desc + dest_desc, model)
    report = dict(source=photo.name, source_sha256=hashlib.sha256(photo.read_bytes()).hexdigest(),
                  crop=[left, top, crop_w, crop_h], output=[plan.width, plan.height],
                  matched_output_bytes=reference.nbytes, output_sha256=hashlib.sha256(reference).hexdigest(),
                  exchange_steps=len(trace), scope='Host inference and mailbox exchange with workstation JPEG decode')
    (out/'full-photo.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report))


def render(out, library, weights, dml_job=None):
    lib = playback_library(library)
    full_src = struct.pack("<2I8H", 0, 0, 0, 5184, 3888, 2592, 1944, 2592, 1944, 0)
    full_dst = struct.pack("<2I8H", 0, 0, 0x0c02, 2592, 1944, 1296, 972, 2592, 1944, 0)
    full = TrimPlan()
    assert lib.m5_plan_trim(full_src, full_dst, ct.byref(full)) == 1
    assert (full.left, full.top, full.width, full.height, full.minimum_pitch) == (
        1296, 972, 5184, 3888, 10368,
    )
    descriptors = (out/"trim-descriptors.bin").read_bytes()
    assert len(descriptors) == 48
    plan = TrimPlan()
    assert lib.m5_plan_trim(descriptors[:24], descriptors[24:], ct.byref(plan)) == 1
    assert (plan.left, plan.top, plan.crop_width, plan.crop_height) == (36, 42, 160, 120)
    assert (plan.width, plan.height, plan.minimum_pitch) == (320, 240, 640)
    invalid = bytearray(descriptors)
    invalid[14:16] = bytes(2)  # Crop center would place the left edge outside the source.
    assert lib.m5_plan_trim(bytes(invalid[:24]), descriptors[24:], ct.byref(plan)) == 0

    width, height = plan.source_width, plan.source_height
    pairs = packed_photo(out/"card-original.jpg", width, height)
    src = frame(pairs, width)
    result = np.full((plan.height, plan.minimum_pitch + 32), 0xa7, np.uint8)
    dst = frame(result, plan.width)
    model = np.fromfile(weights, dtype="<f4")
    dst.pitch -= 64
    assert lib.m5_render_trim(ct.byref(plan), src, dst, model.ctypes.data, model.size, None, None) == 0
    assert (result == 0xa7).all()
    dst.pitch += 64
    updates = []
    callback_type = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_uint, ct.c_uint)

    @callback_type
    def cancel(_, done, total):
        updates.append((done, total))
        return done == 0

    callback = ct.cast(cancel, ct.c_void_p)
    assert lib.m5_render_trim(ct.byref(plan), src, dst, model.ctypes.data, model.size, callback, None) == -1
    assert updates == [(0, 4), (1, 4)]
    result.fill(0xa7)
    assert lib.m5_render_trim(ct.byref(plan), src, dst, model.ctypes.data, model.size, None, None) == 1
    assert (result[:, 2*plan.width:] == 0xa7).all()
    source_pitch = 2 * ((width + 63) & ~63)
    source_raw = np.zeros((height, source_pitch), dtype=np.uint8)
    source_raw[:, :2*width] = pairs.reshape(height, width*2)
    wire_in = source_raw.tobytes()
    wire_out = result[:, :plan.minimum_pitch].tobytes()
    if hasattr(lib, "m5_run_exchange"):
        if dml_job:
            from dml_crop_fixture import replay_tiles
            trace, wire_out = replay_tiles(out, dml_job, lib, wire_in, wire_out, plan, descriptors, model)
            result[:, :plan.minimum_pitch] = np.frombuffer(wire_out, np.uint8).reshape(
                plan.height, plan.minimum_pitch)
        else:
            trace, _ = check_exchange(lib, wire_in, wire_out, plan, descriptors, model)
        (out/"bridge-trace.json").write_text(json.dumps(trace)+"\n", encoding="utf-8")
        (out/"bridge-input.bin").write_bytes(wire_in)
        (out/"bridge-output.bin").write_bytes(wire_out)
        worker = os.environ.get("SR_DML_WORKER")
        if worker:
            rendered = out/"arm-dml-output.bin"
            subprocess.run([sys.executable,Path(__file__).with_name("test_m5_trim_service.py"),
                            "--worker",worker,"--weights",weights,"--fixture",out,
                            "--report",out/"arm-dml.json","--dml-output",rendered,
                            *(["--spatial"] if os.environ.get("SR_DML_SPATIAL") == "1" else []),
                            *(["--chain",os.environ["SR_DML_CHAIN"]] if os.environ.get("SR_DML_CHAIN") else []),
                            *(["--experiment",os.environ["SR_DML_EXPERIMENT"],
                               "--experiment-control",os.environ["SR_DML_CONTROL_CAPTURE"]]
                              if os.environ.get("SR_DML_EXPERIMENT") else [])],check=True)
            wire_out = rendered.read_bytes()
            (out/"bridge-output.bin").write_bytes(wire_out)
            result[:, :plan.minimum_pitch] = np.frombuffer(wire_out,np.uint8).reshape(
                plan.height,plan.minimum_pitch)
    pairs = result[:, :2*plan.width].reshape(plan.height, plan.width//2, 4)
    ycc = np.empty((plan.height, plan.width, 3), np.uint8)
    ycc[:, ::2, 0] = pairs[..., 0]
    ycc[:, 1::2, 0] = pairs[..., 2]
    ycc[..., 1:] = np.repeat(pairs[..., 1::2], 2, axis=1)
    Image.frombytes("YCbCr", (plan.width, plan.height), ycc.tobytes()).save(
        out/"enhanced.jpg", quality=95, subsampling=1)


def encode(out, width, height):
    """Encode the replay's packed pool the way the camera's encoder would.

    The replay hands over the exact bytes the bridge left in the output pool:
    height rows of ``2 * width`` bytes holding Y0, Cb, Y1, Cr quads. The
    hardware JPEG encoder is the one boundary the replay cannot execute, so the
    workstation codec stands in for it here; every byte after this point is
    written by the camera's own recorder.
    """
    raw = (out/"pool-output.bin").read_bytes()
    assert len(raw) == height*2*width, (len(raw), width, height)
    pairs = np.frombuffer(raw, np.uint8).reshape(height, width//2, 4)
    ycc = np.empty((height, width, 3), np.uint8)
    ycc[:, ::2, 0] = pairs[..., 0]
    ycc[:, 1::2, 0] = pairs[..., 2]
    ycc[..., 1:] = np.repeat(pairs[..., 1::2], 2, axis=1)
    Image.frombytes("YCbCr", (width, height), ycc.tobytes()).save(
        out/"pool-encoded.jpg", quality=95, subsampling=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("render", "verify", "encode", "full-photo"))
    for name in ("out", "library", "weights"):
        parser.add_argument(name, type=Path, nargs="?")
    parser.add_argument("--size", help="pool width x height for encode")
    parser.add_argument("--photo", type=Path, help="5184 × 3888 camera JPEG for the full-photo regression")
    parser.add_argument("--dml-job", type=Path, help="Use the assembled native job runner in the crop replay")
    args = parser.parse_args()
    if args.step == 'full-photo':
        if args.photo is None:
            parser.error('full-photo requires --photo')
        full_photo(args.out, args.library, args.weights, args.photo)
    elif args.step == "encode":
        encode(args.out, *map(int, args.size.split("x")))
    elif args.step == "render":
        render(args.out, args.library, args.weights, args.dml_job)
    else:
        with Image.open(args.out/"card-sr.jpg") as saved, Image.open(args.out/"enhanced.jpg") as expected:
            np.testing.assert_array_equal(np.asarray(saved.convert("RGB")), np.asarray(expected.convert("RGB")))


if __name__ == "__main__":
    main()
