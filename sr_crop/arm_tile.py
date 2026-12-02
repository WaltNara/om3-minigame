"""Build and execute the ARM hard-float worker in the instruction simulator."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
import subprocess
import sys
from threading import local

import numpy as np
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP,
)

from geometry import detail_tiles
from sr43_int import Model

PAGE = 0x1000
STOP = 0x400000
MODEL, IN, OUT, JOB, WORK, STACK = (slot * 0x400000 for slot in range(2, 8))
FENCE = b"\xa5" * 16


def build(path, benchmark=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).with_name("sr43_worker.c")
    cc = [sys.executable, "-m", "ziglang", "cc", "-target", "arm-linux-musleabihf",
          "-mcpu=cortex_a53", "-marm", "-std=c11", "-O3", "-Wall", "-Wextra", "-Werror"]
    subprocess.run([*cc, "-ffreestanding", "-fno-stack-protector", "-fno-pic",
                    "-nostdlib", "-static", "-Wl,-e,sr43_run", source, "-o", path],
                   check=True)
    if benchmark:
        benchmark.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([*cc, "-static", source, source.with_name("bench_worker.c"),
                        "-o", benchmark], check=True)


def load_worker(uc, data):
    if data[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 40:
        raise ValueError("Expected a linked little-endian ARM ELF32 worker")
    entry, ph_start = struct.unpack_from("<II", data, 24)
    stride, count = struct.unpack_from("<HH", data, 42)
    segments = []
    for i in range(count):
        kind, offset, addr, _, length, mem_size, flags, _ = struct.unpack_from(
            "<8I", data, ph_start+i*stride
        )
        if kind == 1 and mem_size:
            if mem_size < length or offset+length > len(data):
                raise ValueError("Bad ELF segment size")
            segments.append((addr, mem_size, data[offset:offset+length], flags))
    if not any(flags & 1 and addr <= entry < addr+size for addr, size, _, flags in segments):
        raise ValueError("ELF has no executable entry point")
    low = min(addr for addr, *_ in segments) & -PAGE
    high = (max(addr+size for addr, size, _, _ in segments) + PAGE-1) & -PAGE
    if not 0 < low < high <= STOP:
        raise ValueError("ELF lies outside the code region")
    uc.mem_map(low, high-low)
    for addr, _, segment, _ in segments:
        if segment:
            uc.mem_write(addr, segment)
    return entry


class ArmWorker:
    def __init__(self, model, worker):
        self.model = Model.decode(model)
        self.model_size = len(model)
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.entry = load_worker(uc, worker)
        for address, length in (
            (STOP, PAGE), (MODEL, 0x20000), (IN, 0x80000), (OUT, 0x80000),
            (JOB, PAGE), (WORK, 0x300000), (STACK, 0x10000),
        ):
            uc.mem_map(address, length)
        uc.mem_write(MODEL, model)
        uc.reg_write(UC_ARM_REG_C1_C0_2, 0xf00000)
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)

    def execute(self, luma, *, pitch_extra=0, invalid=None):
        """Run one bounded tile. The malformed descriptors are used by the tests."""
        height, width = luma.shape
        if luma.dtype != np.uint8 or min(width, height) < 3 or width % 3 or height % 3:
            raise ValueError("Expected a uint8 plane with dimensions divisible by three")
        w, h = width//3, height//3
        if max(w, h) > 160 or not 0 <= pitch_extra <= 16:
            raise ValueError("Tile or pitch padding exceeds simulator limits")
        source = np.pad(luma, ((0, 0), (0, pitch_extra)), constant_values=0x37)
        src_pitch = source.shape[1]
        dst_pitch = w*4 + pitch_extra
        dst_size = dst_pitch*h*4
        bytes_in = source.tobytes()
        uc = self.uc
        uc.mem_write(IN, FENCE + bytes_in + FENCE)
        uc.mem_write(OUT, FENCE + b"\xa5"*dst_size + FENCE)
        work_size = self.model.workspace(w, h)
        uc.mem_write(WORK, FENCE)
        uc.mem_write(WORK+16+work_size, FENCE)
        sp = STACK+0xff00
        model_size = self.model_size
        descriptor = [IN+16, OUT+16, w, h, src_pitch, dst_pitch, len(bytes_in), dst_size]
        if invalid == "capacity":
            descriptor[7] = (h*4-1)*dst_pitch+w*4-1
        elif invalid == "input":
            descriptor[4] = width-1
        elif invalid == "workspace":
            work_size -= 1
        elif invalid == "model":
            model_size -= 1
        uc.mem_write(JOB, struct.pack("<8I", *descriptor))
        uc.mem_write(sp, struct.pack("<I", work_size))
        for register, value in (
            (UC_ARM_REG_SP, sp), (UC_ARM_REG_LR, STOP),
            (UC_ARM_REG_R0, MODEL), (UC_ARM_REG_R1, model_size),
            (UC_ARM_REG_R2, JOB), (UC_ARM_REG_R3, WORK+16),
        ):
            uc.reg_write(register, value)
        uc.emu_start(self.entry, STOP, timeout=60_000_000)
        if uc.reg_read(UC_ARM_REG_PC) != STOP:
            raise RuntimeError("ARM tile did not finish within the simulator timeout")
        status = uc.reg_read(UC_ARM_REG_R0)
        output = uc.mem_read(OUT, dst_size+32)
        if output[:16] != FENCE or output[-16:] != FENCE:
            raise AssertionError("ARM worker wrote outside the output buffer")
        if (uc.mem_read(WORK, 16) != FENCE or
                uc.mem_read(WORK+16+self.model.workspace(w, h), 16) != FENCE or
                uc.mem_read(IN, len(bytes_in)+32) != FENCE+bytes_in+FENCE):
            raise AssertionError("ARM worker overwrote an input or workspace guard")
        result = np.frombuffer(output, dtype=np.int8, count=dst_size, offset=16)
        result = result.reshape(h*4, dst_pitch)
        if not np.all(result[:, w*4:] == -91):
            raise AssertionError("ARM worker overwrote output pitch padding")
        if invalid:
            if status != 0 or not np.all(result == -91):
                raise AssertionError("ARM worker did not abort before modifying output")
            return None
        if status != 1:
            raise RuntimeError(f"ARM convolution failed with status {status}")
        return result[:, :w*4].copy()

    def window(self, luma, rectangle):
        (x, y, right, bottom), (a, b, c, d) = rectangle
        residual = self.execute(luma[b*3:d*3, a*3:c*3])
        row, col = (y-b)*4, (x-a)*4
        return (x*4, y*4, right*4, bottom*4), residual[
            row:row+(bottom-y)*4, col:col+(right-x)*4
        ]

    def tiles(self, luma, tile_width, tile_height, *, region=None):
        for rectangle in detail_tiles(luma.shape[1], luma.shape[0], self.model.halo,
                                      tile_width, tile_height, region=region):
            yield self.window(luma, rectangle)


def simulated_tiles(luma, model, program, tile_width, tile_height, workers, *, region=None):
    if workers == 1:
        yield from ArmWorker(model, program).tiles(luma, tile_width, tile_height, region=region)
        return
    # Use independent ARM contexts for workstation replay. Camera threading is
    # independent of this setting.
    halo = Model.decode(model).halo
    rectangles = detail_tiles(luma.shape[1], luma.shape[0], halo, tile_width, tile_height,
                              region=region)
    state = local()

    def init_worker():
        state.arm = ArmWorker(model, program)

    def run(rectangle):
        return state.arm.window(luma, rectangle)

    with ThreadPoolExecutor(max_workers=workers, initializer=init_worker) as pool:
        yield from pool.map(run, rectangles)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--benchmark", type=Path, help="Also build a standalone ARM Linux timer")
    args = parser.parse_args()
    build(args.out, args.benchmark)
