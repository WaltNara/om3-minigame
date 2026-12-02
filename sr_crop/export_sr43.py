"""Calibrate and export a trained PyTorch 4/3 checkpoint for the INT8 worker."""

import argparse
from pathlib import Path
import math

import numpy as np
from PIL import Image, ImageOps

from sr43_int import Layer, Model, VARIANTS


def calibration_patches(paths):
    """Use center and off-center patches while preserving the global 3x3 phase."""
    for path in paths:
        with Image.open(path) as photo:
            luma = ImageOps.exif_transpose(photo).convert("YCbCr").getchannel(0)
        width, height = luma.size
        w, h = min(192, width)//3*3, min(192, height)//3*3
        if not w or not h:
            raise ValueError(f"{path}: expected at least three pixels per axis")
        for fx, fy in ((0.5, 0.5), (0.2, 0.3), (0.7, 0.8)):
            x, y = int((width-w)*fx)//3*3, int((height-h)*fy)//3*3
            yield np.asarray(luma.crop((x, y, x+w, y+h)))


def fixed_layer(weight, bias, input_power, output_power):
    # Activation units are 2**power / 255. A dyadic, per-layer weight
    # scale makes the output conversion a signed rounded right shift.
    largest = float(np.abs(weight).max())
    if not math.isfinite(largest) or not np.isfinite(bias).all():
        raise ValueError("Model contains a non-finite coefficient")
    weight_bits = min(math.floor(math.log2(127/largest)) if largest else 24,
                      30 + input_power-output_power)
    shift = weight_bits + output_power-input_power
    if shift < 0:
        raise ValueError("Calibrated layer requires left shifting. Retrain with scaled features.")
    scaled_weight = np.rint(np.ldexp(weight.astype(np.float64), weight_bits))
    scaled_bias = np.rint(np.ldexp(bias.astype(np.float64)*255, weight_bits-input_power))
    # Retain enough headroom for all supported signed input and weight products.
    while np.any(np.abs(scaled_bias) > (1 << 30)) and shift:
        weight_bits -= 1
        shift -= 1
        scaled_weight = np.rint(np.ldexp(weight.astype(np.float64), weight_bits))
        scaled_bias = np.rint(np.ldexp(bias.astype(np.float64)*255, weight_bits-input_power))
    if np.any(np.abs(scaled_bias) > (1 << 30)):
        raise ValueError("Bias exceeds the INT32 accumulation budget")
    return Layer(scaled_weight.clip(-127, 127).astype(np.int8),
                 scaled_bias.astype(np.int32), shift)


def feature_power(maximum):
    if not math.isfinite(maximum):
        raise ValueError("Non-finite feature observed during calibration")
    return max(-16, math.ceil(math.log2(maximum*255/127))) if maximum else -16


def export(checkpoint, images, output):
    import torch
    from torch.nn import functional as F

    from sr43 import load_model

    network = load_model(checkpoint, "cpu")
    torch.set_num_threads(4)
    blocks = len(network.layers)-2
    width = network.layers[0].out_channels
    assert (width, blocks) in VARIANTS.values()
    hidden_maximum = 0.0
    block_maxima = np.zeros((blocks, 2))
    with torch.inference_mode():
        for patch in calibration_patches(images):
            luma = torch.from_numpy((patch.astype(np.float32)-128)/255)[None, None]
            state = network.layers[0](F.pixel_unshuffle(luma, 3))
            hidden_maximum = max(hidden_maximum, state.abs().max().item())
            for i, block in enumerate(list(network.layers)[1:-1]):
                reduction, _, spatial, _, expansion = block.correction
                first = reduction(state).relu()
                second = spatial(first).relu()
                values = (first.max().item(), second.max().item())
                block_maxima[i] = np.maximum(block_maxima[i], values)
                state = state + expansion(second)
                hidden_maximum = max(hidden_maximum, state.abs().max().item())

    def quantize(conv, in_power, out_power):
        weights = conv.weight.detach().numpy().transpose(0, 2, 3, 1)
        return fixed_layer(weights, conv.bias.detach().numpy(), in_power, out_power)

    # Skip sums stay on the same quantization scale throughout the residual trunk.
    hidden_power = feature_power(hidden_maximum)
    layers = [quantize(network.layers[0], 0, hidden_power)]
    for block, (first, second) in zip(list(network.layers)[1:-1], block_maxima, strict=True):
        reduction, _, spatial, _, expansion = block.correction
        a, b = feature_power(first), feature_power(second)
        layers.extend([quantize(reduction, hidden_power, a), quantize(spatial, a, b),
                       quantize(expansion, b, hidden_power)])
    layers.append(quantize(network.layers[-1], hidden_power, 0))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(Model(width, blocks, layers).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--calibration", required=True, type=Path, nargs="+")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    export(args.checkpoint, args.calibration, args.out)
