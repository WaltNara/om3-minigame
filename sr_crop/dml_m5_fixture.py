"""Export and compare float32 reference tensors for the E147 DML candidate."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


# Bias offset, weight offset, input channels, output channels, kernel width.
# Checked against the C graph before any weights are read.
LAYERS = (
    (0, 12, 3, 12, 1),
    (48, 64, 3, 16, 5),
    (1264, 1280, 16, 16, 3),
    (3584, 3600, 16, 16, 3),
    (5904, 5920, 16, 16, 3),
    (8224, 8240, 16, 16, 3),
    (10544, 10560, 16, 16, 3),
    (12864, 12876, 16, 12, 5),
)
VALUES = 17676


def unpack_layers(raw):
    weights = np.frombuffer(raw, dtype="<f4")
    if weights.size != VALUES or not np.isfinite(weights).all():
        raise ValueError("Invalid SESR-M5 weights")
    result = [(weights[w:w + o*i*k*k].reshape(o, i, k, k), weights[b:b+o])
              for b, w, i, o, k in LAYERS]
    return result, sha256(raw).hexdigest()


def conv(source, layer):
    weight, bias = layer
    kernel = weight.shape[-1]
    radius = kernel // 2
    padded = np.pad(source, ((0, 0), (radius, radius), (radius, radius)))
    windows = sliding_window_view(padded, (kernel, kernel), axis=(1, 2))
    return np.einsum("iyxkl,oikl->oyx", windows, weight, optimize=True) + bias[:, None, None]


def body(stem, layers):
    intermediates = []
    value = stem
    for layer in layers:
        linear = conv(value, layer)
        value = np.maximum(linear, 0)
        intermediates.append((linear, value))
    return intermediates, value + stem


def graph_values(image, layers):
    skip = conv(image, layers[0])
    stem_linear = conv(image, layers[1])
    stem = np.maximum(stem_linear, 0)
    intermediates, residual = body(stem, layers[2:7])
    projection = conv(residual, layers[7])
    pre_shuffle = projection + skip
    output = pre_shuffle.reshape(3, 2, 2, 128, 128).transpose(0, 3, 1, 4, 2).reshape(3, 256, 256)
    return skip, stem_linear, stem, intermediates, residual, projection, pre_shuffle, output


def errors(expected, actual):
    if expected.shape != actual.shape or actual.size == 0:
        raise ValueError(f"Tensor shape mismatch: expected {expected.shape}, got {actual.shape}")
    if not np.isfinite(expected).all() or not np.isfinite(actual).all():
        raise ValueError("Tensor contains nonfinite values")
    delta = np.abs(actual.astype(np.float64) - expected)
    scale = float(np.max(np.abs(expected)))
    return {"shape": list(expected.shape), "max_abs": float(delta.max()),
            "p99_abs": float(np.quantile(delta, 0.99)),
            "rmse": float(np.sqrt(np.mean(delta**2))), "reference_max_abs": scale}


def export(directory, out):
    graph = (directory / "graph.c").read_text(encoding="utf-8")
    layers = re.findall(
        r"^\s*conv\(.*?\(weights\+(\d+)\),\(weights\+(\d+)\),"
        r".*,scratch,128,128,(\d+),(\d+),(\d+),1\);$", graph, re.M
    )
    layout = tuple((int(b), int(w), int(i), int(o), int(k)) for w, b, i, o, k in layers)
    if (layout != LAYERS or graph.count("[i]>0?") != 6
            or "(arena+720896)[i0*1]+(arena+458752)[i0*1]" not in graph
            or "(arena+983040)[i0*1]+(arena+0)[i0*1]" not in graph
            or "enhanced[((c*128+y)*2+p/2)*256+x*2+p%2]" not in graph):
        raise ValueError("Expected the generated 128-pixel SESR-M5 graph")
    layers, weight_sha = unpack_layers((directory / "weights.f32").read_bytes())
    image = np.fromfile(directory / "image.f32", dtype="<f4").reshape(3, 128, 128)
    reference = np.fromfile(directory / "reference.f32", dtype="<f4").reshape(3, 256, 256)
    skip, stem_linear, stem, intermediates, residual, projection, pre_shuffle, output = graph_values(image, layers)
    parity = errors(reference, output)
    if not np.allclose(reference, output, rtol=1e-4, atol=1e-4):
        raise ValueError(f"Residual split failed full-graph parity: {parity}")

    out.mkdir(parents=True, exist_ok=False)
    tensors = {}

    def save(name, array):
        path = out / f"{name}.npy"
        np.save(path, array)
        tensors[name] = {"file": path.name, "shape": list(array.shape),
                         "sha256": sha256(path.read_bytes()).hexdigest()}

    def layer(name, index):
        weight, bias = layers[index]
        save(f"{name}-weights", weight)
        save(f"{name}-bias", bias)

    save("input", image)
    layer("skip", 0)
    save("skip-output", skip)
    layer("stem", 1)
    save("stem-pre-relu", stem_linear)
    save("body-input", stem)
    for index, (linear, activation) in enumerate(intermediates, 1):
        layer(f"conv{index}", index+1)
        save(f"conv{index}-pre-relu", linear)
        save(f"conv{index}-relu", activation)
    save("body-output", residual)
    layer("projection", 7)
    save("projection-output", projection)
    save("pre-shuffle", pre_shuffle)
    save("rgb-output", output)

    # Use distinct channel amplitudes and edge locations to uncover reversed
    # kernels, signed-value handling, lane permutations and padding errors.
    impulse = np.zeros((16, 15, 15), dtype=np.float32)
    for channel in range(16):
        impulse[channel, 4 + channel // 4, 4 + channel % 4] = (channel+1)*(-1)**channel/16
    impulse[0, 0, 0], impulse[15, 14, 14] = -1, 1
    ch, y, x = np.indices(impulse.shape)
    mixed = (((ch*37 + y*13 + x*19) % 89 - 44) / 64).astype(np.float32)
    for name, values in (("impulse", impulse), ("mixed", mixed)):
        save(f"conv1-{name}-input", values)
        save(f"conv1-{name}-pre-relu", conv(values, layers[2]))

    total = sum(i*o*k*k for _, _, i, o, k in LAYERS) * 128**2
    body_macs = 5 * 16**2 * 3**2 * 128**2
    report = {"weights_sha256": weight_sha, "tensor_layout": "CHW", "kernel_layout": "OIHW",
              "dtype": "float32", "padding": "same, zero-filled",
              "body": "five convolutions with ReLU, then add body input",
              "conv_macs_per_tile": total, "body_conv_macs_per_tile": body_macs,
              "body_fraction": body_macs/total, "full_graph_parity": parity, "tensors": tensors}
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "tensors"}, indent=2))


def strip_geometry(graph, report):
    """Compare spatial strip boundaries with the full FP32 trained body."""
    layers, weight_hash = unpack_layers((graph / "weights.f32").read_bytes())
    image = np.fromfile(graph / "image.f32", "<f4").reshape(3, 128, 128)
    stem = np.maximum(conv(image, layers[1]), 0)
    trained = layers[2:7]
    full, _ = body(stem, trained)
    reference = full[-1][1]

    def strips(source, kernels, halo):
        result = np.empty_like(source)
        height = source.shape[1]
        first, requests = 0, 0
        while first < height:
            top = min(max(0, first - halo), height - 24)
            bottom = top + 24
            end = height if bottom == height else bottom - halo
            values = source[:, top:bottom]
            for kernel in kernels:
                values = np.maximum(conv(values, kernel), 0)
            result[:, first:end] = values[:, first-top:end-top]
            first = end
            requests += 1
        return result, requests

    value = stem
    total = 0
    for kernel in trained:
        value, requests = strips(value, [kernel], 1)
        total += requests
    first_pair, pair_requests = strips(stem, trained[:2], 2)
    grouped, triple_requests = strips(first_pair, trained[2:], 3)
    chained, chain_requests = strips(stem, trained, 5)
    short_halo, _ = strips(stem, trained, 4)
    stats = {name: errors(reference, array)["max_abs"] for name, array in (
        ("one_layer", value), ("two_then_three", grouped), ("five_layers", chained),
        ("four_row_halo_negative_control", short_halo))}
    if max(stats["one_layer"], stats["two_then_three"], stats["five_layers"]) > 1e-4:
        raise ValueError(f"Spatial strip geometry changes the trained body: {stats}")
    if stats["four_row_halo_negative_control"] <= 1e-4:
        raise ValueError("Fixture did not expose a missing halo row")
    result = {"model_sha256": weight_hash, "input_sha256": sha256(image.tobytes()).hexdigest(),
              "reference": "full 128x128 FP32 five-layer body after final ReLU",
              "max_abs_error": stats, "strip_rows": 24, "single_layer_requests": total,
              "two_then_three_requests": pair_requests + triple_requests,
              "two_then_three_layer_rows": 24 * (2 * pair_requests + 3 * triple_requests),
              "chain_requests": chain_requests, "chain_layer_rows_computed": chain_requests * 24 * len(trained),
              "full_tile_layer_rows": 128 * len(trained)}
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("export")
    create.add_argument("graph", type=Path)
    create.add_argument("out", type=Path)
    quality = commands.add_parser("matrix-quality", help="Exercise packed integer inference on clipping-prone tiles")
    quality.add_argument("graph", type=Path)
    quality.add_argument("report", type=Path)
    strips = commands.add_parser("strip-geometry", help="Check proposed spatial DML strip halos against the trained body")
    strips.add_argument("graph", type=Path)
    strips.add_argument("report", type=Path)
    compare = commands.add_parser("compare")
    compare.add_argument("expected", type=Path)
    compare.add_argument("actual", type=Path)
    compare.add_argument("--max-abs", type=float, required=True)
    compare.add_argument("--rmse", type=float, required=True)
    args = parser.parse_args()
    if args.command == "export":
        export(args.graph, args.out)
    elif args.command == "strip-geometry":
        strip_geometry(args.graph, args.report)
    elif args.command == "matrix-quality":
        from dml_matrix import MatrixGraph
        layers, weight_hash = unpack_layers((args.graph/"weights.f32").read_bytes())
        model = MatrixGraph(layers)
        c, y, x = np.indices((3,128,128))
        examples = {
            "reference": np.fromfile(args.graph/"image.f32", "<f4").reshape(3,128,128),
            "noise": np.random.default_rng(147).random((3,128,128), dtype=np.float32),
            "checker": ((x+y+c)%2).astype(np.float32),
            "bright_edge": ((x>63)^(c==1)).astype(np.float32),
        }
        report = {}
        for name, image in examples.items():
            reference = graph_values(image,layers)[-1]
            error = np.clip(reference,0,1) - np.clip(model.run(image),0,1)
            report[name] = {"max_error_8bit": float(255*np.max(np.abs(error))),
                            "rmse_8bit": float(255*np.sqrt(np.mean(error**2)))}
        args.report.write_text(json.dumps({"model_sha256":weight_hash,"tiles":report},indent=2)+"\n",
                               encoding="utf-8")
        print(json.dumps(report))
        if any(stats["max_error_8bit"] > 2 for stats in report.values()):
            raise SystemExit(1)
    else:
        if not all(np.isfinite(limit) and limit >= 0 for limit in (args.max_abs, args.rmse)):
            parser.error("Error limits must be finite and nonnegative")
        stats = errors(np.load(args.expected, allow_pickle=False),
                       np.load(args.actual, allow_pickle=False))
        print(json.dumps(stats, indent=2))
        if stats["max_abs"] > args.max_abs or stats["rmse"] > args.rmse:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
