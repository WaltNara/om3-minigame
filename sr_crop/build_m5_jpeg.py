"""Build the SESR-M5 native frame adapter or the file-based JPEG worker."""

import argparse
from pathlib import Path
import re
import subprocess
import sys

import ziglang


def run(args):
    subprocess.run(args, check=True)


def jpeg_sources(jpeg, config, size):
    """Select the pinned upstream static-library sources without CMake/Ninja."""
    upstream = (jpeg/"CMakeLists.txt").read_text(encoding="utf-8")
    match = re.search(r"set\(JPEG_SOURCES (src/jcapimin\.c.*?)\)", upstream, re.S)
    if match is None or "3.1.3" not in upstream:
        raise ValueError("Expected the libjpeg-turbo 3.1.3 source release")
    files = match[1].split()
    config.mkdir(parents=True, exist_ok=True)
    values = {
        "JPEG_LIB_VERSION": "62", "VERSION": "3.1.3",
        "LIBJPEG_TURBO_VERSION_NUMBER": "3001003", "SIZE_T": str(size),
        "BUILD": "20251210", "HIDDEN": "", "INLINE": "inline",
        "THREAD_LOCAL": "__thread", "CMAKE_PROJECT_NAME": "libjpeg-turbo",
        "COPYRIGHT_YEAR": "2025",
    }
    for name in ("jconfig.h", "jconfigint.h", "jversion.h"):
        template = (jpeg/"src"/(name+".in")).read_text(encoding="utf-8")
        # Use the portable C codec and the regular 8-bit baseline JPEG path.
        template = re.sub(r"(?m)^#cmakedefine .*$", "", template)
        template = re.sub(r"@(\w+)@", lambda m: values[m[1]], template)
        (config/name).write_text(template, encoding="utf-8")
    return [jpeg/file for file in files]


def build(graph, jpeg, out, platform, frame_only, playback_service=False, matrix_backend=False,
          dml_weights=None, dml_spatial=False, dml_chain=False, dml_experiment=False,
          dml_adaptive=False, release_layout=None):
    root = Path(__file__).resolve().parent
    suffix = ".exe" if sys.platform == "win32" else ""
    zig = Path(ziglang.__file__).resolve().with_name(f"zig{suffix}")
    if platform == "arm":
        target = ["-target", "arm-linux-musleabihf", "-mcpu=cortex_a15"]
    elif sys.platform == "win32":
        target = ["-target", "x86_64-windows-gnu"]
    else:
        target = []
    out.mkdir(parents=True, exist_ok=True)
    config = out/f"config-{platform}"
    config.mkdir(exist_ok=True)
    includes = []
    if not frame_only and not playback_service:
        sources = jpeg_sources(jpeg, config, 4 if platform == "arm" else 8)
        includes = ["-I", config, "-I", jpeg/"src"]
    objects = []
    runtime = ("m5_frame.c", "m5_playback.c", "m5_exchange.c") if frame_only or playback_service else ("m5_jpeg.c",)
    if playback_service and platform == "arm":
        runtime += ("m5_trim_service.c",)
    if matrix_backend:
        runtime += ("m5_matrix.c",)
    if dml_weights and platform == "arm":
        runtime += ("m5_dml_device.c",)
        includes += ["-I",dml_weights.parent,"-DM5_PLAYBACK_DML"]
        if dml_spatial:
            includes += ["-DM5_DML_SPATIAL"]
        if dml_chain:
            includes += ["-DM5_DML_CHAIN"]
        if dml_experiment:
            includes += ["-DM5_DML_EXPERIMENT"]
        if dml_adaptive:
            includes += ["-DM5_ADAPTIVE_CHAIN"]
        if release_layout is not None:
            includes += [f"-DM5_RELEASE_LAYOUT={release_layout}"]
    for source in (graph, *(root/name for name in runtime)):
        obj = config/(source.stem+".o")
        run([zig, "cc", *target, "-std=c11", "-O3", "-ffp-contract=off",
             *(["-fPIC"] if frame_only else []),
             "-Wall", "-Wextra", "-Wno-unused-function", "-Werror",
             "-I", root, *includes, "-c", source, "-o", obj])
        objects.append(obj)
    if playback_service and platform == "arm":
        output = out/"M5PLAY.BIN"
        run([zig, "cc", *target, "-static", "-s", "-O3", *objects, "-lm", "-o", output])
    elif frame_only and platform == "arm":
        output = out/"libom3-m5-frame.a"
        run([zig, "ar", "rcs", output, *objects])
    elif frame_only or playback_service:
        output = out/("m5-frame.dll" if suffix else "libm5-frame.so")
        run([zig, "cc", *target, "-shared", *objects, "-lm", "-o", output])
    else:
        output = out / ("om3-m5-crop" if platform == "arm" else f"om3-m5-crop-host{suffix}")
        run([zig, "cc", *target, "-static", "-s", "-O3", *includes, *objects, *sources, "-lm", "-o", output])
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--jpeg", type=Path, help="libjpeg-turbo source tree for the file worker")
    component = parser.add_mutually_exclusive_group()
    component.add_argument("--frame-only", action="store_true",
                           help="build the decoded frame adapter with no JPEG dependency")
    component.add_argument("--playback-service", action="store_true",
                           help="build the Linux playback service and host exchange library")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--platform", choices=("arm", "host"), action="append")
    parser.add_argument("--matrix-backend", action="store_true", help="Include the candidate integer tile executor")
    parser.add_argument("--dml-weights", type=Path, help="Generated m5_dml_weights.inc for the ARM playback service")
    parser.add_argument("--dml-spatial", action="store_true")
    parser.add_argument("--dml-chain", action="store_true")
    parser.add_argument("--dml-experiment", action="store_true")
    parser.add_argument("--dml-adaptive", action="store_true")
    parser.add_argument("--release-layout", type=int)
    args = parser.parse_args()
    if not args.frame_only and not args.playback_service and not args.jpeg:
        parser.error("--jpeg is required for the file-based worker")
    if args.dml_weights and not args.playback_service:
        parser.error("--dml-weights requires --playback-service")
    if args.dml_spatial and not args.dml_weights:
        parser.error("--dml-spatial requires --dml-weights")
    if args.dml_chain and not args.dml_spatial:
        parser.error("--dml-chain requires --dml-spatial")
    if args.dml_experiment and (not args.dml_spatial or args.dml_chain):
        parser.error("--dml-experiment requires --dml-spatial alone")
    if args.dml_adaptive and not args.dml_chain:
        parser.error("--dml-adaptive requires --dml-chain")
    if args.release_layout is not None and not args.dml_adaptive:
        parser.error("--release-layout requires --dml-adaptive")
    jpeg = args.jpeg.resolve() if args.jpeg else None
    for platform in args.platform or ("arm", "host"):
        build(args.graph.resolve(), jpeg, args.out.resolve(), platform, args.frame_only, args.playback_service,
              args.matrix_backend or bool(args.dml_weights and not args.dml_spatial), args.dml_weights,
              args.dml_spatial, args.dml_chain, args.dml_experiment, args.dml_adaptive,
              args.release_layout)


if __name__ == "__main__":
    main()
