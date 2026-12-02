"""Compare M5's pitched frame API to whole-image PyTorch inference."""

import argparse
import ctypes as ct
from pathlib import Path

import numpy as np

from compare_pretrained import sesr_m5_graph, torch_rgb


class Frame(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("capacity", ct.c_size_t), ("pitch", ct.c_size_t),
                ("width", ct.c_uint), ("height", ct.c_uint)]


class Crop(ct.Structure):
    _fields_ = [(name, ct.c_uint) for name in ("left", "top", "width", "height")]


def packed_reference(rgb):
    rgb = np.clip(rgb, 0, 255)
    luma = rgb @ np.array([.299, .587, .114], dtype=np.float32)
    cb = (rgb[..., 2] - luma) / 1.772
    cr = (rgb[..., 0] - luma) / 1.402
    values = np.stack((luma[:, ::2], 128 + (cb[:, ::2] + cb[:, 1::2]) / 2,
                       luma[:, 1::2], 128 + (cr[:, ::2] + cr[:, 1::2]) / 2), axis=-1)
    return np.floor(np.clip(values, 0, 255) + .5).astype(np.uint8).reshape(len(rgb), -1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("library", "weights", "checkpoint"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    lib = ct.CDLL(str(args.library.resolve()))
    run = lib.m5_render_crop
    run.argtypes = [ct.POINTER(Frame), Crop, ct.POINTER(Frame), ct.c_void_p, ct.c_size_t]
    run.restype = ct.c_int
    weights = np.fromfile(args.weights, dtype="<f4")

    w, h = 258, 242
    pitch = 2*w + 14
    src = np.random.default_rng(147).integers(0, 256, (h, pitch), np.uint8)
    before = src.copy()
    pairs = src[:, :2*w].reshape(h, w//2, 4).astype(np.float32)
    y = pairs[..., ::2].reshape(h, w)
    cb, cr = (np.repeat(pairs[..., i]-128, 2, axis=1) for i in (1, 3))
    rgb = np.stack((y + 1.402*cr, y - .344136*cb - .714136*cr, y + 1.772*cb), -1)
    reference = torch_rgb(sesr_m5_graph(args.checkpoint))(np.clip(rgb, 0, 255))
    source = Frame(src.ctypes.data, (h-1)*pitch+2*w, pitch, w, h)

    for x, y0, cw, ch in ((64, 60, 129, 121), (0, 0, 113, 112), (135, 131, 123, 111)):
        dw, dh = 2*cw, 2*ch
        dp = dw*2 + 19
        output = np.full((dh+2, dp), 0xa7, np.uint8)
        dst = Frame(output[1].ctypes.data, dp*(dh-1)+2*dw, dp, dw, dh)
        crop = Crop(x, y0, cw, ch)
        for bad in (Frame(dst.data, dst.capacity-1, dp, dw, dh),
                    Frame(dst.data, dst.capacity, dw*2-1, dw, dh),
                    Frame(source.data, dst.capacity, dp, dw, dh)):
            assert run(source, crop, bad, weights.ctypes.data, weights.size) == 0
        assert run(source, Crop(w-cw+1, y0, cw, ch), dst, weights.ctypes.data, weights.size) == 0
        assert run(source, crop, dst, weights.ctypes.data, weights.size-1) == 0
        assert np.all(output == 0xa7)
        assert run(source, crop, dst, weights.ctypes.data, weights.size) == 1
        assert np.all(output[[0, -1]] == 0xa7) and np.all(output[:, 2*dw:] == 0xa7)
        expected = packed_reference(reference[2*y0:2*y0+dh, 2*x:2*x+dw])
        error = np.abs(expected.astype(np.int16) - output[1:-1, :2*dw].astype(np.int16))
        assert error.max() <= 1 and error.mean() < .002, (error.max(), error.mean())
        print(f"Crop ({x},{y0}) {cw}x{ch}: max byte error {error.max()}, mean {error.mean():.6f}")
    assert np.array_equal(src, before)
    print("PASS crop positions, tile seams, photo edges, pitch, bounds, aliasing and source preservation")


if __name__ == "__main__":
    main()
