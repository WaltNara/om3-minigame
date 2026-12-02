"""Cross-build an Arm hard-float convolution and compare it with scalar output."""

import argparse
import random
import struct
import subprocess
import sys
from pathlib import Path

from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)


def build(out, benchmark):
    out.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).with_name("neon_probe.c")
    obj = out/"neon_probe.o"
    zig = [sys.executable, "-m", "ziglang"]
    cc = [*zig, "cc", "-target", "arm-linux-musleabihf", "-mcpu=cortex_a53",
          "-marm", "-std=c11", "-O3", "-Wall", "-Wextra", "-Werror"]
    subprocess.run([*cc, "-ffreestanding", "-fno-stack-protector", "-fno-pic",
                    "-c", source, "-o", obj], check=True)
    if benchmark:
        subprocess.run([*cc, "-static", "-pthread", obj, source.with_name("bench_neon.c"),
                        "-o", out/"bench_neon"], check=True)
    return text_section(obj.read_bytes())


def text_section(elf):
    # ELF32 little-endian ARM. The object contains a single entry at .text+0.
    if elf[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<H", elf, 18)[0] != 40:
        raise ValueError("Expected a little-endian ELF32 ARM object")
    start = struct.unpack_from("<I", elf, 32)[0]
    stride, count, names_index = struct.unpack_from("<HHH", elf, 46)
    sections = [struct.unpack_from("<10I", elf, start+i*stride) for i in range(count)]
    names = sections[names_index][4]
    for index, section in enumerate(sections):
        name = names + section[0]
        if elf[name:name+6] == b".text\0":
            if any(s[1] in (4, 9) and s[7] == index and s[5] for s in sections):
                raise ValueError("The probe .text section needs relocation")
            offset, size = section[4:6]
            return elf[offset:offset+size]
    raise ValueError("The probe has no .text section")


def scalar(inp, weights, width, height):
    for y in range(height - 2):
        for x in range(width - 2):
            patch = [
                inp[(y*width+x+ky*width+kx)*16+c]
                for ky in range(3) for kx in range(3) for c in range(16)
            ]
            for channel in range(16):
                filt = weights[channel*144:(channel+1)*144]
                yield sum(value*weight for value, weight in zip(patch, filt))


def check(code, width, height, inp, weights):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    text, src, weights_at, dst, stack = (i * 0x10000 for i in range(1, 6))
    for address in (text, src, weights_at, dst, stack):
        uc.mem_map(address, 0x10000)
    uc.mem_write(text, code)
    uc.mem_write(src, struct.pack(f"{len(inp)}b", *inp))
    uc.mem_write(weights_at, struct.pack(f"{len(weights)}b", *weights))
    uc.mem_write(dst, b"\xa5"*0x10000)
    end = text + 0xf000
    sp = stack + 0xff00
    uc.mem_write(sp, struct.pack("<I", height))
    for register, value in (
        (UC_ARM_REG_C1_C0_2, 0xf00000), (UC_ARM_REG_FPEXC, 0x40000000),
        (UC_ARM_REG_SP, sp), (UC_ARM_REG_LR, end),
        (UC_ARM_REG_R0, src), (UC_ARM_REG_R1, weights_at),
        (UC_ARM_REG_R2, dst+16), (UC_ARM_REG_R3, width),
    ):
        uc.reg_write(register, value)
    uc.emu_start(text, end)
    expected = tuple(scalar(inp, weights, width, height))
    payload = len(expected)*4
    actual = struct.unpack(f"<{len(expected)}i", uc.mem_read(dst+16, payload))
    if actual != expected:
        index = next(i for i, (a, b) in enumerate(zip(actual, expected)) if a != b)
        raise AssertionError(f"Output {index}: {actual[index]} vs {expected[index]}")
    for fence in (dst, dst+16+payload):
        if uc.mem_read(fence, 16) != b"\xa5"*16:
            raise AssertionError("Output fence was overwritten")
    return len(actual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--build-bench", action="store_true", help="Also build the Linux timer")
    args = parser.parse_args()
    code = build(args.out, args.build_bench)
    rng = random.Random(147)
    total = 0
    for width, height in ((2, 4), (4, 2), (3, 3), (9, 7)):
        inp = [rng.randrange(-128, 128) for _ in range(width*height*16)]
        weights = [rng.randrange(-128, 128) for _ in range(16*144)]
        total += check(code, width, height, inp, weights)
    total += check(code, 4, 3, [-128]*(4*3*16), [-128]*(16*144))
    print(f"Arm hard-float NEON matched {total} signed convolution sums and all fences.")


if __name__ == "__main__":
    main()
