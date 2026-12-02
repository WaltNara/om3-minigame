"""Check the native crop worker against the trained model on matching JPEGs."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from sys import executable
from time import perf_counter

import numpy as np
from PIL import Image, ImageOps

from compare_pretrained import sesr_m5_graph, torch_rgb


def verify(host, weights, checkpoint, photo, out, guest_python=None, guest=None):
    out.mkdir(parents=True, exist_ok=True)
    fixture = out/"input.jpg"
    output = out/"output.jpg"
    with Image.open(photo) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.crop((2051, 1637, 2309, 1879)).save(fixture, quality=95, subsampling=1)
    original = sha256(fixture.read_bytes()).hexdigest()
    host = host.resolve()
    weights = weights.resolve()
    command = [str(host), str(fixture), str(output), str(weights)]
    start = perf_counter()
    subprocess.run(command, check=True)
    host_seconds = perf_counter()-start
    before = output.read_bytes()
    collision = subprocess.run(command, capture_output=True)
    if collision.returncode != 1 or output.read_bytes() != before:
        raise AssertionError("Existing output changed")
    same_path = subprocess.run([host, fixture, fixture, weights], capture_output=True)
    if same_path.returncode != 1:
        raise AssertionError("Worker accepted identical input and output paths")

    damaged = out/"truncated.jpg"
    damaged.write_bytes(fixture.read_bytes()[:-12])
    rejected = out/"should-not-exist.jpg"
    bad = subprocess.run([host, damaged, rejected, weights], capture_output=True)
    if bad.returncode != 1 or rejected.exists():
        raise AssertionError("Truncated JPEG left an output behind")
    rotated = out/"orientation-6.jpg"
    exif = Image.Exif()
    exif[274] = 6
    with Image.open(fixture) as img:
        img.save(rotated, exif=exif)
    bad = subprocess.run([host, rotated, rejected, weights], capture_output=True)
    if bad.returncode != 1 or rejected.exists():
        raise AssertionError("Unsupported orientation produced an output")

    with Image.open(fixture) as img:
        src = np.array(img.convert("RGB"), dtype=np.float32)
    full = torch_rgb(sesr_m5_graph(checkpoint))(src)
    height, width = src.shape[:2]
    y, x = (height-height//2)//2*2, (width-width//2)//2*2
    expected = full[y:y+2*(height//2), x:x+2*(width//2)]
    expected = Image.fromarray(np.clip(np.floor(expected+.5), 0, 255).astype(np.uint8))
    reference = out/"reference.jpg"
    expected.save(reference, quality=95, subsampling=1)
    actual = np.asarray(Image.open(output)).astype(np.int16)
    error = np.abs(actual-np.asarray(Image.open(reference)).astype(np.int16))
    if error.mean() > .15 or (error > 2).mean() > .01:
        raise AssertionError(f"JPEG output disagrees with the full-frame model, mean error {error.mean():.3f}")
    report = {
        "input_sha256": original, "host_seconds": host_seconds,
        "weights_sha256": sha256(weights.read_bytes()).hexdigest(),
        "output": [int(actual.shape[1]), int(actual.shape[0])],
        "reference_mean_absolute_error": float(error.mean()),
        "reference_max_absolute_error": int(error.max()),
        "host_arm_jpeg_byte_identical": None,
        "collision_rejected": True, "truncation_rejected": True, "orientation_rejected": True,
    }
    if guest:
        guest_output = out/"arm.jpg"
        start = perf_counter()
        subprocess.run([guest_python or executable, Path(__file__).with_name("run_m5_guest.py"),
                        guest, fixture, guest_output, weights], check=True)
        report["arm_userspace_simulator_seconds"] = perf_counter()-start
        report["host_arm_jpeg_byte_identical"] = guest_output.read_bytes() == before
        report["arm_worker_sha256"] = sha256(guest.read_bytes()).hexdigest()
        if not report["host_arm_jpeg_byte_identical"]:
            with Image.open(guest_output) as image:
                np.testing.assert_array_equal(np.asarray(image), actual)
    if sha256(fixture.read_bytes()).hexdigest() != original:
        raise AssertionError("Worker changed its input")
    report["original_preserved"] = True
    print(json.dumps(report, indent=2))
    (out/"report.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("host", "weights", "checkpoint", "photo", "out", "guest", "guest-python"):
        parser.add_argument(f"--{name}", type=Path, required=name not in ("guest", "guest-python"))
    args = parser.parse_args()
    verify(**vars(args))


if __name__ == "__main__":
    main()
