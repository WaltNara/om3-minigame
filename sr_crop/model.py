"""Pinned, bias-free eSR-MAX 2x filters and their AM33 integer implementation."""
import hashlib
import subprocess
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work/sr-crop"
REV = "20b724c25703a6f96f9db11143de45ab2bc7526b"
MODELS = {
    "K3_C2": "677d01291830d5cea52fb59e6e4269c64c56dec3b72a17b255f3bb596908d5ed",
    "K3_C4": "37c499af8aad5f9c927ad5c78b27d1f7b5b27cf2e55340028d93b676a0bf3de8",
    "K5_C4": "2e9aea40118982546be878fd027c72250fe2b9b2d992e70d905d7292e4c1dd84",
    "K5_C8": "2ec0fe4a11ce1bb5fc0332d70b37047f32be8848833a594ff40720004566186f",
}
TILE = 64
Q = 4096


def weights(name):
    filename = f"eSR-MAX_s2_{name}.model"
    path = WORK / "references" / filename
    if not path.is_file():
        url = f"https://raw.githubusercontent.com/pnavarre/eSR/{REV}/model-files/{filename}"
        with urllib.request.urlopen(url, timeout=30) as response:
            data = response.read(16384)
        if hashlib.sha256(data).hexdigest() != MODELS[name]:
            raise ValueError(f"Unexpected upstream weights for {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != MODELS[name]:
        raise ValueError(f"Unexpected weights in {path}")
    # Each pinned PyTorch archive holds one contiguous float32 tensor. Do not load pickle.
    with zipfile.ZipFile(path) as z:
        storage, = (n for n in z.namelist() if n.startswith("archive/data/"))
        k, c = (int(s[1:]) for s in name.split("_"))
        return np.frombuffer(z.read(storage), dtype="<f4").reshape(c, 4, k, k)


def quantize(filters):
    q = np.rint(filters * Q).astype(np.int32)
    if 255 * np.abs(q).sum(axis=(-1, -2)).max() + Q // 2 >= 2**31:
        raise ValueError("Possible signed accumulator overflow")
    return q


def infer(padded, filters):
    """Valid cross-correlation, maximum over filters per phase, then pixel shuffle."""
    k = filters.shape[-1]
    windows = sliding_window_view(padded, (k, k))
    h, w = windows.shape[:2]
    # Bound the workspace even for a large photo.
    out = np.empty((2*h, 2*w), np.uint8)
    for row in range(0, h, 16):
        strip = windows[row:row+16]
        pixels = np.einsum("yxij,cpij->yxcp", strip, filters, optimize=False).max(axis=2)
        if filters.dtype.kind == "i":
            pixels = (pixels + Q//2) // Q
        else:
            pixels = np.rint(pixels)
        out[2*row:2*(row+len(strip))] = pixels.reshape(len(strip), w, 2, 2).transpose(0, 2, 1, 3).reshape(2*len(strip), 2*w).clip(0, 255)
    return out


def build_kernel(q, out, exhaustive=False):
    """Generate a position-independent, filter-specialized row kernel."""
    k = q.shape[-1]
    stride = TILE + k - 1
    # a0 = input with halo, a1 = top output, d1 = bottom output, d0 = 1..TILE.
    code = [".am33_2", ".text", ".global sr_row", "sr_row:",
            "movm [d2,d3,a2,a3],(sp)", "add -8,sp", "mov d1,a2", "mov a0,a3",
            "add d0,a3", "pixel:"]
    # For every patch value in [lo, hi], dot(w, patch) <=
    # hi*sum(positive weights) + lo*sum(negative weights). Skip a candidate
    # only when it cannot change maxout. This bound is exact even at an edge.
    bounded = not exhaustive and k >= 5 and len(q) >= 4
    if bounded:
        code.extend(["mov 255,d1", "clr d2"])
        for y, x in np.ndindex(k, k):
            code.extend([f"movbu ({y*stride+x},a0),d0", "cmp d1,d0", "bge 7f",
                         "mov d0,d1", "7:", "cmp d2,d0", "ble 8f", "mov d0,d2", "8:"])
        code.extend(["mov d1,(0,sp)", "mov d2,(4,sp)"])
    for phase in range(4):
        # Evaluate the filter with the largest response on flat fields first.
        order = np.argsort(-q[:,phase].sum(axis=(1,2)))
        for i, c in enumerate(order):
            filt = q[c, phase]
            if bounded and i:
                pos = int(filt[filt > 0].sum())
                neg = int(filt[filt < 0].sum())
                # GAS's immediate multiply uses an AM33 encoding outside the
                # supported guest ISA. Use the base register multiply throughout.
                code.extend(["mov (4,sp),d0", f"mov {pos},d2", "mul d2,d0", "mov (0,sp),d1",
                             f"mov {neg},d2", "mul d2,d1", "add d1,d0", "cmp d3,d0", "bgt 6f",
                             "jmp 1f", "6:"])
            code.append("clr d2")
            for y, x in np.ndindex(k, k):
                weight = int(filt[y, x])
                if weight:
                    code.extend([f"movbu ({y*stride+x},a0),d0", f"mov {weight},d1",
                                 "mul d1,d0", "add d0,d2"])
            if i:
                code.extend(["cmp d3,d2", "ble 1f"])
            code.extend(["mov d2,d3", "1:"])
        code.extend(["add 2048,d3", "asr 12,d3", "cmp 0,d3", "bge 2f", "clr d3", "2:",
                     "cmp 255,d3", "ble 3f", "mov 255,d3", "3:",
                     f"movbu d3,({phase%2},a{1+phase//2})"])
    code.extend(["inc a0", "add 2,a1", "add 2,a2", "cmp a3,a0", "beq 4f", "jmp pixel",
                 "4:", "add 8,sp", "movm (sp),[d2,d3,a2,a3]", "ret [],4"])
    asm, obj, binary = (out / f"kernel.{ext}" for ext in ("s", "o", "bin"))
    if k == 5:
        for source in ("ycc_tile.s", "ycc_job.s"):
            code.append(Path(__file__).with_name(source).read_text(encoding="ascii"))
    asm.write_text("\n".join(code) + "\n", encoding="ascii")
    tools = ROOT / "work/toolchain"
    subprocess.run([tools/"gas/as-new", "-o", obj, asm], check=True)
    # Resolve all local branch relocations before extracting raw code.
    elf = out / "kernel.elf"
    subprocess.run([tools/"ld/ld-new", "-Ttext", "0", "-e", "sr_row", "-o", elf, obj], check=True)
    subprocess.run([tools/"binutils/objcopy", "-O", "binary", "-j", ".text", elf, binary], check=True)
    if k == 5:
        symbols = subprocess.check_output([tools/"binutils/nm-new", elf], text=True)
        for symbol, filename in (("sr_ycc_tile", "ycc-entry.txt"), ("sr_ycc_step", "job-entry.txt")):
            entry, = (row.split()[0] for row in symbols.splitlines() if row.endswith(f" T {symbol}"))
            (out/filename).write_text(str(int(entry, 16)), encoding="ascii")
    return binary
