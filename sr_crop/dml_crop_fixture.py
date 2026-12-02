"""Feed a software SESR-M5 device through the native simulator job runner."""

import ctypes as ct
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import numpy as np

from dml_m5_fixture import graph_values, unpack_layers
from m5_playback_fixture import check_exchange

TILE_RUN = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_void_p, ct.c_void_p)
INPUT_BYTES = 3 * 128 * 128 * 4
OUTPUT_BYTES = 3 * 256 * 256 * 4


class TileBackend(ct.Structure):
    _fields_ = [("run", TILE_RUN), ("context", ct.c_void_p)]


@contextmanager
def matrix_runtime(lib, graph):
    from dml_matrix import feature_view, simulate_projection
    project_fn = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_uint, ct.c_uint, ct.c_void_p, ct.c_void_p)

    class Device(ct.Structure):
        _fields_ = [("project", project_fn), ("context", ct.c_void_p)]

    failures = []

    @project_fn
    def project(_, layer, count, source, output):
        try:
            bank, bias, shift, _, channels = graph.layers[layer]
            raw = (ct.c_ubyte * (15*16*1408)).from_address(source)
            dense = (ct.c_ubyte * (15*10*1408)).from_address(output)
            result = simulate_projection(raw, bank, bias, shift, count, channels)
            # Write only the returned positions. The C caller consumes the valid extent.
            p = np.arange(count)
            feature_view(dense, 10)[p//15, 0, p%15, :len(bias)] = result
            return 1
        except Exception as error:
            failures.append(error)
            return 0

    lib.m5_matrix_open.argtypes = [Device]
    lib.m5_matrix_open.restype = ct.c_void_p
    lib.m5_matrix_tile.argtypes = [ct.c_void_p]*3
    lib.m5_matrix_tile.restype = ct.c_int
    lib.m5_matrix_close.argtypes = [ct.c_void_p]
    lib.m5_matrix_close.restype = None
    context = lib.m5_matrix_open(Device(project, None))
    if not context:
        raise MemoryError("Could not allocate the packed SESR-M5 tile workspace")
    def execute(tile):
        result = np.empty((3,256,256), dtype="<f4")
        status = lib.m5_matrix_tile(context, tile.ctypes.data, result.ctypes.data)
        if failures:
            raise failures[0]
        if status != 1:
            raise ValueError("Packed SESR-M5 tile failed")
        return result
    try:
        yield execute
    finally:
        lib.m5_matrix_close(context)


def replay_tiles(out, job, lib, source, reference, plan, descriptors, model):
    lib.m5_run_exchange_with_backend.argtypes = [
        ct.c_void_p, ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_void_p,
        ct.c_void_p, ct.POINTER(TileBackend)]
    lib.m5_run_exchange_with_backend.restype = ct.c_int
    folder = out / "dml-tiles"
    folder.mkdir()
    layers, model_sha256 = unpack_layers(model.tobytes())
    matrix = None
    if os.environ.get("SR_DML_MATRIX") == "1":
        from dml_matrix import MatrixGraph
        matrix = MatrixGraph(layers)
        schedule = []
        for index, (bank, bias, shift, kernel, channels) in enumerate(matrix.layers):
            filename = f"bank-{index}.i16"
            (folder / filename).write_bytes(bank.tobytes())
            schedule.append(dict(bank=filename, bias=bias.tolist(), shift=shift,
                                 kernel=kernel, channels=channels))
        (folder / "matrix.json").write_text(json.dumps(schedule), encoding="utf-8")
    tiles = []

    def exchange(tile_handler, rejected=False):
        failures = []
        index = 0

        @TILE_RUN
        def run(_, source_ptr, output_ptr):
            nonlocal index
            try:
                index += 1
                result = tile_handler(index, ct.string_at(source_ptr, INPUT_BYTES))
                if isinstance(result, int):
                    return result
                assert len(result) == OUTPUT_BYTES
                ct.memmove(output_ptr, result, OUTPUT_BYTES)
                return 1
            except Exception as error:
                failures.append(error)
                return 0

        try:
            return check_exchange(lib, source, reference, plan, descriptors, model,
                                  TileBackend(run, None), rejected)
        finally:
            if failures:
                raise failures[0]

    def prepare(index, pixels):
        # This is the device model for the test. Actual E147 packing and
        # arithmetic still require captures from the physical accelerator.
        tile = np.frombuffer(pixels, dtype="<f4").reshape(3, 128, 128)
        rgb = execute(tile) if matrix else graph_values(tile, layers)[-1]
        if matrix:
            np.testing.assert_array_equal(rgb, matrix.run(tile))
        result = rgb.astype("<f4", copy=False).tobytes()
        (folder / f"input-{index}.bin").write_bytes(pixels)
        if not matrix:
            (folder / f"software-{index}.bin").write_bytes(result)
        tiles.append({"id": index, "inputSha256": sha256(pixels).hexdigest(),
                      "outputSha256": sha256(result).hexdigest()})
        return result

    with matrix_runtime(lib, matrix) if matrix else nullcontext() as execute:
        _, expected = exchange(prepare)
    (folder / "tiles.json").write_text(json.dumps(tiles), encoding="utf-8")
    native_report = folder / "native-tiles.json"
    subprocess.run(["node", Path(__file__).with_name("dml_replay.mjs"), native_report,
                    "--standalone", job, folder], check=True)
    native = json.loads(native_report.read_bytes())["standalone"]
    assert native["tiles"] == tiles and native["clockedDeviceIrq"]
    if matrix:
        assert native["matrixSubmissions"] == len(tiles)*8*73

    def readback(index, pixels):
        entry = tiles[index-1]
        assert entry["id"] == index and sha256(pixels).hexdigest() == entry["inputSha256"]
        result = (folder / f"readback-{index}.bin").read_bytes()
        assert sha256(result).hexdigest() == entry["outputSha256"]
        return result

    trace, output = exchange(readback)
    assert output == expected
    delta = np.abs(np.frombuffer(output, np.uint8).astype(np.int16) -
                   np.frombuffer(reference, np.uint8))
    assert delta.max() <= 1
    for status in (0, -1):
        exchange(lambda index, pixels: status if index == 3 else readback(index, pixels),
                 rejected=True)
    result = {"tiles": len(tiles), "weightsSha256": model_sha256,
              "runnerSha256": native["jobSha256"], "maxPackedByteDelta": int(delta.max()),
              "partialOutputRejectedOnError": True, "partialOutputRejectedOnCancel": True,
              "arithmetic": "candidate signed int16 software model" if matrix else "software FP32 model",
              "tensorLayout": "portable planar RGB",
              "physicalDmlInference": False}
    if matrix:
        result["nativeMatrixSubmissions"] = native["matrixSubmissions"]
    (out / "dml-crop.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    return trace, output
