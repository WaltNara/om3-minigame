"""Compare two camera-worker ELFs on identical luma in the ARM simulator."""

import argparse
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
from unicorn import UC_HOOK_CODE

from arm_tile import ArmWorker
from enhance import image_planes


def count_instructions(worker, luma):
    count = 0

    def instruction(uc, address, size, user_data):
        nonlocal count
        count += 1

    hook = worker.uc.hook_add(UC_HOOK_CODE, instruction)
    try:
        output = worker.execute(luma)
    finally:
        worker.uc.hook_del(hook)
    return output, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--photo", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=6)
    args = parser.parse_args()
    if args.pairs < 2 or args.pairs % 2:
        parser.error("--pairs must be a positive even number of at least two")

    bundle = args.model.read_bytes()
    workers = [ArmWorker(bundle, path.read_bytes()) for path in (args.before, args.after)]
    halo = workers[0].model.halo
    width, height = 128 + 2*halo, 96 + 2*halo
    (plane, _, _), _ = image_planes(args.photo)
    x, y = (plane.width - 3*width)//6*3, (plane.height - 3*height)//6*3
    if min(x, y) < 0:
        parser.error("The photo must fit a production-sized tile and its context")
    tile = np.asarray(plane.crop((x, y, x + 3*width, y + 3*height)))

    reference = workers[0].execute(tile)
    np.testing.assert_array_equal(workers[1].execute(tile), reference)
    times = [[], []]
    for pair in range(args.pairs):
        for index in ((0, 1) if pair % 2 == 0 else (1, 0)):
            start = perf_counter()
            result = workers[index].execute(tile)
            times[index].append(perf_counter() - start)
            np.testing.assert_array_equal(result, reference)
    old, new = (median(t) for t in times)
    print(f"{width} x {height} packed cells, {reference.size} equal residual samples")
    print(f"Median of {args.pairs} warm runs per ELF, one simulator context: "
          f"{1000*old:.1f} -> {1000*new:.1f} ms ({old/new:.2f}x)")

    # Trace separately so instrumentation never affects the timed tile.
    # Warmed Unicorn translation blocks can predate a newly registered hook.
    (old_tile, old_count), (new_tile, new_count) = [
        count_instructions(ArmWorker(bundle, path.read_bytes()), tile[:18, :24])
        for path in (args.before, args.after)
    ]
    np.testing.assert_array_equal(new_tile, old_tile)
    print(f"Guest instructions on an 8 x 6 packed tile: {old_count:,} -> {new_count:,} "
          f"({100*(1-new_count/old_count):.1f}% reduction)")


if __name__ == "__main__":
    main()
