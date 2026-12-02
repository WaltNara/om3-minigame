"""Evaluate pretrained 2x filters or run the E147 saved-photo experiment."""
import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageOps

from geometry import crop_box, project_box
from model import MODELS, TILE, WORK, build_kernel, infer, quantize, weights

BICUBIC = Image.Resampling.BICUBIC


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def middle(im, width, height, halo=0):
    x = (im.width - width)//2
    y = (im.height - height)//2
    return im.crop((x-halo, y-halo, x+width+halo, y+height+halo))


def psnr(a, b):
    mse = np.mean(np.square(a.astype(np.float64) - b))
    return round(10*math.log10(255**2/mse), 3) if mse else None


def samples(names):
    import skimage.data
    for name in names:
        source = getattr(skimage.data, name)()
        yield name, Image.fromarray(source).convert("RGB")


def benchmark():
    # Fixed scene set, same crop for every candidate. These are full-reference simulations.
    report = {}
    filters = {model: quantize(weights(model)) for model in MODELS}
    metrics = {model: [] for model in ("bicubic", "Lanczos", *filters)}
    for name, im in samples(["camera", "astronaut", "chelsea", "coffee", "brick", "grass"]):
        target = middle(im.convert("L"), 224, 224)
        lo = target.resize((112, 112), BICUBIC)
        methods = {"bicubic": np.array(lo.resize(target.size, BICUBIC)),
                   "Lanczos": np.array(lo.resize(target.size, Image.Resampling.LANCZOS))}
        for model, q in filters.items():
            halo = q.shape[-1]//2
            methods[model] = infer(np.pad(np.array(lo), halo, mode="edge"), q)
        target = np.array(target)[8:-8, 8:-8]
        report[name] = {}
        for label, pixels in methods.items():
            score = psnr(pixels[8:-8, 8:-8], target)
            metrics[label].append(score)
            report[name][label] = score
    mean = {k: round(float(np.mean(v)), 3) for k, v in metrics.items()}
    save_json(WORK/"benchmark.json", {"metric": "Y PSNR dB, border shaved 8 HR pixels",
                                     "scenes": report, "mean_dB": mean})
    print(json.dumps(mean))


def detail_quality(photo, point, name):
    # Known-reference check on one detail: reduce by 2x, reconstruct, then
    # compare with the original pixels. The camera's teleconverter is separate.
    x, y = point
    with Image.open(photo) as im:
        if not (152 <= x <= im.width-152 and 120 <= y <= im.height-120):
            raise ValueError("Choose a detail at least 152 x 120 pixels inside the image")
        target = im.convert("L").crop((x-152, y-120, x+152, y+120))
    low = target.resize((152, 120), BICUBIC)
    q = quantize(weights(name))
    methods = {"bicubic": np.array(low.resize(target.size, BICUBIC)),
               "Lanczos": np.array(low.resize(target.size, Image.Resampling.LANCZOS)),
               name: infer(np.pad(np.array(low), q.shape[-1]//2, mode="edge"), q)}
    truth = np.array(target)[8:-8,8:-8]
    print(json.dumps({label: psnr(a[8:-8,8:-8], truth) for label, a in methods.items()}))


def save_preview(photo, origin, out):
    with Image.open(photo) as original:
        if original.getexif().get(274, 1) != 1:
            raise ValueError("The preview trial expects a JPEG stored upright")
        size = original.size
        box = crop_box(size, origin)
        preview = original.convert("RGB")
    preview.thumbnail((800, 600), Image.Resampling.LANCZOS)
    x, y, right, bottom = project_box(box, size, (0, 0, *preview.size))
    ImageDraw.Draw(preview).rectangle((x, y, right-1, bottom-1), outline="white", width=2)
    preview.save(out/"crop-preview.jpg", quality=94)
    save_json(out/"preview.json", dict(source=size, crop=box, preview=preview.size,
                                      outline=(x, y, right, bottom)))


def prepare(out, name):
    config = json.loads((out/"scene.json").read_text())
    with Image.open(out/"card-original.jpg") as im:
        ycc = np.asarray(im.convert("YCbCr"))
        box = crop_box(im.size, config.get("crop_origin"))
    x, y, right, bottom = box
    q = quantize(weights(name))
    halo = q.shape[-1]//2
    # Retain real neighbours outside the crop and extend at the photo boundary.
    ys = np.clip(np.arange(y-halo, bottom+halo), 0, ycc.shape[0]-1)
    xs = np.clip(np.arange(x-halo, right+halo), 0, ycc.shape[1]-1)
    padded = ycc[ys[:, None], xs, 0]
    (out/"input.y").write_bytes(padded.tobytes())
    save_json(out/"layout.json", dict(width=right-x, height=bottom-y, x=x, y=y,
                                     source_width=ycc.shape[1], source_height=ycc.shape[0],
                                     halo=halo, tile=TILE))
    if config.get("packed"):
        # Model the ISP's 0x0c02 buffer: Y0, Cb, Y1, Cr for every pixel pair.
        packed = np.empty((*ycc.shape[:2], 2), np.uint8)
        packed[..., 0] = ycc[..., 0]
        samples = (ycc[:, 0::2, 1:].astype(np.uint16) + ycc[:, 1::2, 1:] + 1) // 2
        packed[:, 0::2, 1], packed[:, 1::2, 1] = samples[..., 0], samples[..., 1]
        (out/"input.ycc").write_bytes(packed.tobytes())


def color_copy(y, cb, cr):
    return Image.merge("YCbCr", (Image.fromarray(y), cb, cr)).convert("RGB")


def check_same_jpeg_pixels(first, second):
    with Image.open(first) as a, Image.open(second) as b:
        if a.size != b.size or ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox():
            raise ValueError(f"Decoded pixels differ: {first.name}, {second.name}")


def recorder_jpeg(source):
    # The recorder supplies its own EXIF. Keep the JPEG scan and remove
    # leading APP segments that could carry a second EXIF or stale thumbnail.
    data = source.read_bytes()
    at = 2
    while data[at] == 255 and 224 <= data[at+1] <= 239:
        at += 2 + int.from_bytes(data[at+2:at+4], "big")
    return data[:2] + data[at:]


def finish(out, name):
    layout = json.loads((out/"layout.json").read_text())
    w, h, halo = (layout[k] for k in ("width", "height", "halo"))
    src = np.fromfile(out/"input.y", np.uint8).reshape(h+2*halo, w+2*halo)
    native = np.fromfile(out/"guest.y", np.uint8).reshape(2*h, 2*w)
    f = weights(name)
    reference = infer(src, quantize(f))
    np.testing.assert_array_equal(native, reference)
    err = np.abs(native.astype(np.int16) - infer(src, f))
    config = json.loads((out/"scene.json").read_text())
    origin_x, origin_y = layout["x"], layout["y"]
    box = (origin_x, origin_y, origin_x+w, origin_y+h)
    with Image.open(out/"card-original.jpg") as im:
        y, cb, cr = im.convert("YCbCr").crop(box).split()
    size = (2*w, 2*h)
    cb, cr = cb.resize(size, BICUBIC), cr.resize(size, BICUBIC)
    if config.get("packed"):
        actual = np.fromfile(out/"guest.ycc", np.uint8).reshape(2*h, 2*w, 2)
        packed = np.fromfile(out/"input.ycc", np.uint8).reshape(
            layout["source_height"], layout["source_width"], 2)
        chroma = packed[origin_y:origin_y+h, origin_x:origin_x+w, 1]
        expanded = np.repeat(np.repeat(chroma.reshape(h, w//2, 2), 2, axis=0), 2, axis=1)
        np.testing.assert_array_equal(actual[..., 1], expanded.reshape(2*h, 2*w))
        chans = tuple(Image.fromarray(np.repeat(actual[:, i::2, 1], 2, axis=1)) for i in (0, 1))
        sr = color_copy(native, *chans)
    else:
        sr = color_copy(native, cb, cr)
    sr.save(out/"enhanced.jpg", quality=95, subsampling=0)
    # Show a 1:1 output detail, centred on a point in the source photo.
    px, py = config["detail"] or (origin_x+w//2, origin_y+h//2)
    cx = 2*(px - origin_x)
    cy = 2*(py - origin_y)
    dw, dh = min(520, size[0]), min(400, size[1])
    x, y0 = min(max(cx-dw//2, 0), size[0]-dw), min(max(cy-dh//2, 0), size[1]-dh)
    box = (x, y0, x+dw, y0+dh)
    cb, cr = cb.crop(box), cr.crop(box)
    def baseline(method):
        return color_copy(np.array(y.resize(size, method).crop(box)), cb, cr)
    images = [("Bicubic 2x", baseline(BICUBIC)), ("Lanczos 2x", baseline(Image.Resampling.LANCZOS)),
              (f"Emulator: eSR-MAX 2x {name}", sr.crop(box))]
    sheet = Image.new("RGB", (len(images)*dw, dh+24), "white")
    for i, (label, image) in enumerate(images):
        sheet.paste(image, (i*dw, 24))
        ImageDraw.Draw(sheet).text((i*dw+5, 5), label, fill="black")
    sheet.save(out/"comparison.png")
    save_json(out/"parity.json", dict(guest_pixels=native.size, integer_mismatches=0,
              max_luma_error_vs_float=int(err.max()), mean_luma_error_vs_float=float(err.mean())))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["benchmark", "run", "preview", "quality", "prepare", "finish", "verify-card"])
    p.add_argument("--model", choices=MODELS, default="K5_C4")
    p.add_argument("--photo", type=Path, help="landscape JPEG for the playback trial")
    p.add_argument("--full", action="store_true", help="use the original JPEG at native resolution")
    p.add_argument("--crop-origin", nargs=2, type=int, metavar=("X", "Y"),
                   help="top-left crop location in source pixels, default center")
    p.add_argument("--packed", action="store_true", help="exercise the native 0x0c02 tile adapter")
    p.add_argument("--detail", nargs=2, type=int, metavar=("X", "Y"),
                   help="source-image point for the 1:1 comparison panel")
    p.add_argument("--exhaustive", action="store_true", help="disable exact filter skipping for a cost control")
    p.add_argument("--out", type=Path, default=WORK/"playback")
    args = p.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.command == "benchmark":
        benchmark()
    elif args.command == "quality":
        if not args.photo or not args.detail:
            p.error("quality needs --photo and --detail X Y")
        detail_quality(args.photo, args.detail, args.model)
    elif args.command == "preview":
        if not args.photo:
            p.error("preview needs --photo")
        save_preview(args.photo, args.crop_origin, out)
    elif args.command == "prepare":
        prepare(out, args.model)
    elif args.command == "finish":
        finish(out, args.model)
    elif args.command == "verify-card":
        check_same_jpeg_pixels(out/"card-sr.jpg", out/"enhanced.jpg")
        check_same_jpeg_pixels(out/"card-original.jpg", out/"scene.jpg")
    else:
        if args.full:
            if not args.photo:
                p.error("--full needs --photo")
            with Image.open(args.photo) as im:
                if im.format != "JPEG" or im.getexif().get(274, 1) != 1 or im.size != (5184,3888):
                    p.error("--full expects an upright 5184 x 3888 OM-3 JPEG")
            (out/"scene.jpg").write_bytes(recorder_jpeg(args.photo))
        elif args.photo:
            with Image.open(args.photo) as im:
                scene = ImageOps.exif_transpose(im).convert("RGB")
        else:
            _, scene = next(samples(["rocket"]))  # held out from the six benchmark crops
        if not args.full:
            scene = ImageOps.fit(scene, (400, 300), method=Image.Resampling.LANCZOS)
            scene.save(out/"scene.jpg", quality=95, subsampling=0)
        if args.packed and (args.model not in ("K5_C4", "K5_C8") or args.full):
            p.error("--packed uses a 5x5 kernel and the 400 x 300 playback fixture")
        save_json(out/"scene.json", dict(detail=args.detail, exhaustive=args.exhaustive,
                                        crop_origin=args.crop_origin, packed=args.packed))
        build_kernel(quantize(weights(args.model)), out, args.exhaustive)
        subprocess.run(["node", str(Path(__file__).with_name("playback.mjs")), str(out),
                        sys.executable, args.model], check=True,
                       env={**os.environ, "OM_EMU_MODEL": "E147"})


if __name__ == "__main__":
    main()
