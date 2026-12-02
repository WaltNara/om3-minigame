"""Apply or replay the OM-3 4/3 playback enhancement on the workstation."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from geometry import detail_crop
from trial import check_same_jpeg_pixels, recorder_jpeg


def output_size(size):
    if any(dimension < 3 or dimension % 3 for dimension in size):
        raise ValueError("Each input dimension must be a positive multiple of three")
    return tuple(dimension // 3 * 4 for dimension in size)


def image_planes(source):
    with Image.open(source) as photo:
        if photo.format != "JPEG":
            raise ValueError("Playback Enhance expects a JPEG")
        upright = ImageOps.exif_transpose(photo)
        size = output_size(upright.size)
        return upright.convert("YCbCr").split(), size


def inference_setup(device, threads):
    import torch

    if threads is not None:
        torch.set_num_threads(threads)
    return "cuda" if device == "auto" and torch.cuda.is_available() else (
        "cpu" if device == "auto" else device
    )


def enhance(source, destination, *, checkpoint=None, quantized=None, arm_elf=None,
            device="auto", threads=None, arm_workers=1,
            tile_width=128, tile_height=96, crop=False, crop_origin=None):
    if source.resolve() == destination.resolve():
        raise ValueError("Choose a different path for the enhanced copy")
    start = time.perf_counter()
    (luma, cb, cr), size = image_planes(source)
    region = None
    input_size = luma.size
    if crop or crop_origin is not None:
        region = detail_crop(luma.size, crop_origin)
        left, top, right, bottom = region
        input_size = (right-left, bottom-top)
        size = output_size(input_size)
    decoded = time.perf_counter()
    if quantized is not None:
        from arm_tile import simulated_tiles

        windows = simulated_tiles(np.asarray(luma), Path(quantized).read_bytes(),
                                  Path(arm_elf).read_bytes(), tile_width, tile_height, arm_workers,
                                  region=region)
        result = apply_residuals(luma, size, windows, region=region)
        engine = "arm-neon-simulator"
    elif checkpoint is None:
        result = luma.resize(size, Image.Resampling.LANCZOS, box=region)
        engine = "lanczos"
    else:
        import torch

        from sr43 import load_model, tiles

        engine = inference_setup(device, threads)
        model = load_model(checkpoint, engine)
        low = torch.from_numpy(np.array(luma, dtype=np.float32) / 255)[None, None]
        windows = ((box, residual.numpy() * 255)
                   for box, residual in tiles(model, low, tile_width, tile_height, region=region))
        result = apply_residuals(luma, size, windows, region=region)
    chroma = [plane.resize(size, Image.Resampling.BICUBIC, box=region) for plane in (cb, cr)]
    image = Image.merge("YCbCr", (result, *chroma))
    processed = time.perf_counter()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix=".jpg", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        image.save(temporary, quality=95, subsampling=1)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "input": input_size,
        "output": size,
        "engine": engine,
        **({"source": luma.size, "crop_box": region} if region is not None else {}),
        "seconds": {stage: round(duration, 3) for stage, duration in (
            ("decode", decoded-start), ("process", processed-decoded),
            ("encode_and_write", time.perf_counter()-processed),
        )},
    }


def apply_residuals(luma, size, windows, *, region=None):
    offset_x = offset_y = 0
    resize_box = None
    if region is not None:
        left, top, right, bottom = region
        offset_x, offset_y = left//3*4, top//3*4
        # Keep enough samples across the crop edge for the bicubic filter.
        context_x, context_y = max(left-3, 0), max(top-3, 0)
        luma = luma.crop((context_x, context_y, min(right+3, luma.width), min(bottom+3, luma.height)))
        resize_box = (left-context_x, top-context_y, right-context_x, bottom-context_y)
    base = np.array(luma.convert("F").resize(size, Image.Resampling.BICUBIC, box=resize_box))
    out = np.empty((size[1], size[0]), dtype=np.uint8)
    for (left, top, right, bottom), residual in windows:
        left, right = left-offset_x, right-offset_x
        top, bottom = top-offset_y, bottom-offset_y
        correction = base[top:bottom, left:right] + residual
        out[top:bottom, left:right] = np.rint(correction).clip(0, 255).astype(np.uint8)
    return Image.fromarray(out)


def playback(options, args):
    out = args.out.resolve()
    if args.photo.resolve().parent == out:
        raise ValueError("Choose a playback output directory separate from the source JPEG")
    out.mkdir(parents=True, exist_ok=True)
    with Image.open(args.photo) as photo:
        if photo.format != "JPEG" or photo.getexif().get(274, 1) != 1:
            raise ValueError("The E147 replay expects an upright JPEG")
        output_size(photo.size)
        if args.crop or args.crop_origin is not None:
            detail_crop(photo.size, args.crop_origin)
    (out/"scene.jpg").write_bytes(recorder_jpeg(args.photo))
    (out/"enhance-options.json").write_text(json.dumps({
        key: str(value.resolve()) if isinstance(value, Path) else value
        for key, value in options.items()
    }), encoding="utf-8")
    subprocess.run(["node", str(Path(__file__).with_name("playback.mjs")), str(out),
                    sys.executable, "detail"], check=True,
                   env={**os.environ, "OM_EMU_MODEL": "E147"})


def main():
    # Called by the replay after selecting a virtual-card picture.
    if len(sys.argv) == 3 and sys.argv[1] in ("process-card", "verify-card"):
        out = Path(sys.argv[2])
        if sys.argv[1] == "process-card":
            options = json.loads((out/"enhance-options.json").read_text(encoding="utf-8"))
            data = enhance(out/"card-original.jpg", out/"enhanced.jpg", **options)
            (out/"enhance-result.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        else:
            check_same_jpeg_pixels(out/"card-original.jpg", out/"scene.jpg")
            check_same_jpeg_pixels(out/"card-sr.jpg", out/"enhanced.jpg")
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run", "playback"])
    parser.add_argument("photo", type=Path)
    backend = parser.add_mutually_exclusive_group(required=True)
    backend.add_argument("--checkpoint", type=Path)
    backend.add_argument("--quantized", type=Path, help="Execute INT8 inference in the ARM simulator")
    backend.add_argument("--lanczos", action="store_true", help="Use the conventional baseline")
    parser.add_argument("--arm-elf", type=Path, help="ARM ELF built by arm_tile.py")
    parser.add_argument("--arm-workers", type=int, default=1, help="Parallel simulator contexts")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--crop", action="store_true", help="Enhance the centered half-width, half-height crop")
    parser.add_argument("--crop-origin", nargs=2, metavar=("X", "Y"), type=int,
                        help="Enhance a half-size crop at this top-left point in source pixels")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    if not 1 <= args.arm_workers <= 16:
        parser.error("--arm-workers must be in the range 1–16")
    if bool(args.quantized) != bool(args.arm_elf):
        parser.error("--quantized and --arm-elf must be used together")
    if args.arm_workers != 1 and not args.quantized:
        parser.error("--arm-workers requires --quantized")
    options = dict(checkpoint=args.checkpoint, quantized=args.quantized, arm_elf=args.arm_elf,
                   device=args.device, threads=args.threads, arm_workers=args.arm_workers,
                   crop=args.crop, crop_origin=args.crop_origin)
    if args.command == "playback":
        playback(options, args)
    else:
        print(json.dumps(enhance(args.photo, args.out, **options), indent=2))


if __name__ == "__main__":
    main()
