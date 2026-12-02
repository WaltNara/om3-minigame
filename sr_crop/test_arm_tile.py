"""Check ARM inference, malformed jobs, tile seams and optional E147 replay."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image

from arm_tile import ArmWorker, simulated_tiles
from enhance import apply_residuals, image_planes
from export_sr43 import fixed_layer
from geometry import detail_crop
from sr43_int import Layer, Model, VARIANTS, infer, layer_shapes
from trial import check_same_jpeg_pixels


def fixture(variant, seed):
    width, blocks = VARIANTS[variant]
    rng = np.random.default_rng(seed)
    layers = []
    for i, shape in enumerate(layer_shapes(width, blocks)):
        count = np.prod(shape[1:])
        weights = rng.integers(-7, 8, shape, dtype=np.int8)
        bias = rng.integers(-25, 26, shape[0], dtype=np.int32)
        shift = max(2, int(np.sqrt(count)*3).bit_length()-1)
        if i == 0:
            bias[:4] = [-20000, 20000, 1024, -1024]
        layers.append(Layer(weights, bias, shift))
    return Model(width, blocks, layers).encode()


def check_models(elf):
    rng = np.random.default_rng(147)
    exact = 0
    for variant in VARIANTS:
        worker = ArmWorker(fixture(variant, 147), elf)
        for size in [(3, 3), (3, 15), (12, 3), (18, 27)]:
            luma = rng.integers(0, 256, size, dtype=np.uint8)
            actual = worker.execute(luma, pitch_extra=7)
            np.testing.assert_array_equal(actual, infer(luma, worker.model))
            exact += actual.size
    return exact


def check_seams_and_errors(elf, bundle):
    worker = ArmWorker(bundle, elf)
    luma = np.random.default_rng(8).integers(0, 256, (42, 57), dtype=np.uint8)
    reference = infer(luma, worker.model)
    stitched = np.empty(reference.shape, dtype=np.int8)
    for (left, top, right, bottom), tile in worker.tiles(luma, 9, 7):
        stitched[top:bottom, left:right] = tile
    np.testing.assert_array_equal(stitched, reference)
    for (left, top, right, bottom), tile in simulated_tiles(luma, bundle, elf, 9, 7, 2):
        np.testing.assert_array_equal(tile, reference[top:bottom, left:right])
    for invalid in ("capacity", "input", "workspace", "model"):
        worker.execute(luma, pitch_extra=5, invalid=invalid)
    return reference.size


def check_rounding(elf):
    model = Model.decode(fixture("compact", 10))
    for layer in model.layers:
        layer.weights = np.zeros_like(layer.weights)
        layer.bias = np.zeros_like(layer.bias)
    luma = np.zeros((3, 3), dtype=np.uint8)
    head = model.layers[-1]
    for shift in (0, 1, 7, 30):
        head.shift = shift
        half = (1 << shift)//2
        head.bias[:] = [-(1 << 30), 1 << 30, -128, 127, -half-1, -half, 1-half, -1,
                        0, 1, half-1, half, half+1, -3, 3, 128]
        actual = ArmWorker(model.encode(), elf).execute(luma, pitch_extra=1)
        np.testing.assert_array_equal(actual, infer(luma, model))


def check_residual_range(elf):
    model = Model.decode(fixture("standard", 1))
    for layer in model.layers:
        layer.weights = np.zeros_like(layer.weights)
        layer.bias = np.zeros_like(layer.bias)
        layer.shift = 0
    # Two (-128)*(-128) products in the same pair exceed signed INT16.
    stem = model.layers[0]
    stem.weights[0, 1, 1, [0, 8]] = -128
    stem.shift = 9
    stem.bias[1:3] = np.array([-128, 127]) * 512
    # The expansion adds the skip in INT32 before narrowing to INT8.
    model.layers[3].bias[1:3] = [200, -200]
    head = model.layers[-1]
    for channel in range(3):
        head.weights[channel, 1, 1, channel] = 1
    luma = np.zeros((3, 3), dtype=np.uint8)
    output = ArmWorker(model.encode(), elf).execute(luma, pitch_extra=3)
    np.testing.assert_array_equal(output, infer(luma, model))
    np.testing.assert_array_equal(output.ravel()[:3], [64, 72, -73])


def check_export_coefficients():
    kernel = np.array([0.25, -0.5], dtype=np.float32).reshape(1, 1, 1, 2)
    bias = np.array([2/255], dtype=np.float32)
    layer = fixed_layer(kernel, bias, input_power=-1, output_power=0)
    np.testing.assert_array_equal(layer.weights.ravel(), [32, -64])
    np.testing.assert_array_equal(layer.bias, [512])
    assert layer.shift == 8


def check_large_tile(elf, bundle, photo):
    worker = ArmWorker(bundle, elf)
    (luma, _, _), _ = image_planes(photo)
    # Include the largest standard interior tile and its context on all sides.
    left, top = (luma.width-432)//6*3, (luma.height-336)//6*3
    if min(left, top) < 0:
        raise ValueError("The reference photo must be at least 432 by 336")
    pixels = np.asarray(luma.crop((left, top, left+432, top+336)))
    actual = worker.execute(pixels, pitch_extra=12)
    np.testing.assert_array_equal(actual, infer(pixels, worker.model))
    print(f"Full-size tile with context matched all {actual.size} reference pixels.")


def check_crop_tiles(elf, bundle):
    luma = np.random.default_rng(13).integers(0, 256, (60, 78), dtype=np.uint8)
    worker = ArmWorker(bundle, elf)
    reference = infer(luma, worker.model)
    for origin in (None, (200, -7), (7, 23)):
        region = detail_crop((78, 60), origin)
        left, top, right, bottom = (c//3*4 for c in region)
        if origin == (200, -7):
            assert (left, top, right, bottom) == (52, 0, 104, 40)
        stitched = np.empty((bottom-top, right-left), dtype=np.int8)
        count = 0
        for (x, y, r, b), tile in simulated_tiles(luma, bundle, elf, 7, 6, 2, region=region):
            assert left <= x < r <= right and top <= y < b <= bottom
            stitched[y-top:b-top, x-left:r-left] = tile
            count += tile.size
        assert count == stitched.size
        np.testing.assert_array_equal(stitched, reference[top:bottom, left:right])


def check_playback(out, worker, bundle, name="playback", crop_box=None, crop_args=()):
    height, width = 54, 72
    y, x = np.mgrid[:height, :width]
    rgb = np.deg2rad(x*30 + y*11)
    rgb = np.stack([128 + 90*np.sin(rgb+k) for k in (0, 1, 2)], axis=-1)
    photo = out/"fixture.jpg"
    Image.fromarray(rgb.astype(np.uint8)).save(photo, quality=95)
    path = out/name
    subprocess.run([sys.executable, Path(__file__).with_name("enhance.py"), "playback",
                    photo, "--quantized", bundle, "--arm-elf", worker, "--out", path,
                    *crop_args], check=True)
    report = json.loads((path/"emulator.json").read_text(encoding="utf-8"))
    assert report["inference"] == "arm-neon-simulator"
    assert all(report[k] for k in ("playbackSelectedCopy", "originalBytesPreserved", "savedPixelsVerified"))
    (luma, cb, cr), size = image_planes(path/"card-original.jpg")
    residual = infer(np.asarray(luma), Model.decode(bundle.read_bytes()))
    assert np.count_nonzero(residual) > residual.size//4
    expected_y = apply_residuals(luma, size, [((0, 0, *size), residual)])
    chroma = [p.resize(size, Image.Resampling.BICUBIC) for p in (cb, cr)]
    expected = out/f"{name}-expected.jpg"
    result = Image.merge("YCbCr", (expected_y, *chroma))
    if crop_box is not None:
        assert report["crop_box"] == list(crop_box)
        result = result.crop(tuple(c//3*4 for c in crop_box))
    assert report["output"] == list(result.size)
    result.save(expected, quality=95, subsampling=1)
    check_same_jpeg_pixels(expected, path/"card-sr.jpg")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--playback", action="store_true")
    parser.add_argument("--photo", type=Path, help="Also check one production-sized tile from this JPEG")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    elf = args.worker.read_bytes()
    bundle = fixture("standard", 73)
    model = args.out/"standard-fixture.sr43"
    model.write_bytes(bundle)
    exact = check_models(elf)
    seam = check_seams_and_errors(elf, bundle)
    check_rounding(elf)
    check_residual_range(elf)
    check_export_coefficients()
    check_crop_tiles(elf, bundle)
    print(f"All three models match the scalar reference ({exact} pixels), and {seam} stitched pixels match.")
    print("Rounding, saturation, pitch padding and invalid descriptors passed.")
    print("Centered, edge-clamped and off-center crop tiles match full-frame inference.")
    if args.photo:
        check_large_tile(elf, bundle, args.photo)
    if args.playback:
        check_playback(args.out, args.worker, model)
        check_playback(args.out, args.worker, model, "playback-center", (18, 12, 54, 39), ("--crop",))
        check_playback(args.out, args.worker, model, "playback-edge", (36, 6, 72, 33),
                       ("--crop-origin", "71", "7"))
        print("E147 reopened the full image and both crops. Their JPEGs match the scalar reference.")


if __name__ == "__main__":
    main()
