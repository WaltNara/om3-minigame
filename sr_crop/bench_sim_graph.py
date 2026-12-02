"""Build and time complete trained 2× graphs under ARMv8 instruction emulation."""

import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

import numpy as np
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, Uc, UcError
from unicorn.arm_const import (
    UC_CPU_ARM_CORTEX_A15, UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
    UC_ARM_REG_R3, UC_ARM_REG_SP,
)

from arm_tile import FENCE, PAGE, STOP, load_worker

WEIGHTS, SOURCE, OUTPUT, WORKSPACE, STACK = (n * 0x1000000 for n in range(1, 6))


def build(directory, variant):
    root = Path(__file__).resolve().parent
    cc = [sys.executable, "-m", "ziglang", "cc", "-target", "arm-linux-musleabihf",
          "-mcpu=cortex_a15", "-marm", "-std=c11", "-O3", "-ffp-contract=off",
          "-Wall", "-Wextra", "-Wno-unused-function", "-Werror", "-I", root]
    flags = ["-DSR_SCALAR", "-fno-vectorize", "-fno-slp-vectorize"] if variant == "scalar" else []
    obj = directory/f"{variant}.o"
    subprocess.run([*cc, *flags, "-fno-stack-protector", "-c", directory/"graph.c", "-o", obj], check=True)
    guest = directory/f"{variant}.elf"
    subprocess.run([*cc, "-static", "-nostartfiles", "-Wl,-e,sr_graph", obj, "-lm", "-o", guest], check=True)
    subprocess.run([*cc, "-static", obj, root/"bench_sim_graph.c", "-lm",
                    "-o", directory/f"bench-{variant}"], check=True)
    return guest


class Guest:
    def __init__(self, directory, program):
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        # Unicorn has an AArch32 A15 model and no Cortex-A53 timing model.
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        self.entry = load_worker(uc, program.read_bytes())
        patch = (directory/"image.f32").read_bytes()
        weights = (directory/"weights.f32").read_bytes()
        self.reference = np.fromfile(directory/"reference.f32", dtype="<f4")
        self.output_bytes = self.reference.nbytes
        self.workspace = int((directory/"workspace.txt").read_text(encoding="ascii")) * 4
        for address, size in ((STOP, PAGE), (SOURCE, len(patch)), (WEIGHTS, len(weights)),
                              (OUTPUT, self.output_bytes+32), (WORKSPACE, self.workspace+32),
                              (STACK, 0x10000)):
            if size >= 0x1000000:
                raise ValueError("Benchmark tensor exceeds its guest address range")
            uc.mem_map(address, (size+PAGE-1)&-PAGE)
        uc.mem_write(SOURCE, patch)
        uc.mem_write(WEIGHTS, weights)
        uc.mem_write(OUTPUT, FENCE)
        uc.mem_write(OUTPUT+16+self.output_bytes, FENCE)
        uc.mem_write(WORKSPACE, FENCE)
        uc.mem_write(WORKSPACE+16+self.workspace, FENCE)
        uc.reg_write(UC_ARM_REG_C1_C0_2, 0xf00000)
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)

    def run(self):
        uc = self.uc
        for register, value in ((UC_ARM_REG_SP, STACK+0xff00), (UC_ARM_REG_LR, STOP),
                                (UC_ARM_REG_R0, SOURCE), (UC_ARM_REG_R1, WEIGHTS),
                                (UC_ARM_REG_R2, OUTPUT+16), (UC_ARM_REG_R3, WORKSPACE+16)):
            uc.reg_write(register, value)
        start = perf_counter()
        try:
            uc.emu_start(self.entry, STOP, timeout=180_000_000)
        except UcError as error:
            pc = uc.reg_read(UC_ARM_REG_PC)
            raise RuntimeError(f"ARM graph stopped at 0x{pc:x} ({uc.mem_read(pc, 4).hex()})") from error
        seconds = perf_counter()-start
        if uc.reg_read(UC_ARM_REG_PC) != STOP:
            raise RuntimeError("ARM graph did not complete")
        for address, size in ((OUTPUT, self.output_bytes), (WORKSPACE, self.workspace)):
            if uc.mem_read(address, 16) != FENCE or uc.mem_read(address+16+size, 16) != FENCE:
                raise AssertionError("ARM graph overwrote its workspace or output guard")
        actual = np.frombuffer(uc.mem_read(OUTPUT+16, self.output_bytes), dtype="<f4")
        np.testing.assert_allclose(actual, self.reference, atol=0.0002, rtol=0)
        error = float(np.max(np.abs(actual-self.reference)))
        return seconds, error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory from lower_sim_graph.py")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--variants", nargs="+", choices=["scalar", "neon"], default=["scalar", "neon"])
    parser.add_argument("--reuse", action="store_true", help="Reuse already built ELFs")
    parser.add_argument("--skip-warmup", action="store_true", help="Include the first execution in the timings")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    report = {}
    for variant in args.variants:
        elf = args.directory/f"{variant}.elf" if args.reuse else build(args.directory, variant)
        guest = Guest(args.directory, elf)
        print(f"{variant}: {guest.workspace:,} bytes of scratch", flush=True)
        if not args.skip_warmup:
            guest.run()
        times, errors = zip(*(guest.run() for _ in range(args.runs)), strict=True)
        report[variant] = {"median_seconds": median(times), "runs_seconds": times,
                           "max_abs_error": max(errors), "workspace_bytes": guest.workspace,
                           "warmed_up": not args.skip_warmup}
        print(json.dumps(report[variant]), flush=True)
    (args.directory/"benchmark.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
