"""Candidate E147 terminal-stage packing and integer SESR-M5 reference."""

import numpy as np
from hashlib import sha256
from numpy.lib.stride_tricks import sliding_window_view

ACTIVATION_BITS = 10
ACTIVATION_SCALE = 1 << ACTIVATION_BITS


def weight_bank(matrix):
    """Candidate 512-input bank. The Human head writes 25 lanes per group."""
    outputs, inputs = matrix.shape
    if matrix.dtype != np.dtype("<i2") or not (1 <= outputs <= 25 and 1 <= inputs <= 512):
        raise ValueError("Expected 1..25 by 1..512 little-endian int16 weights")
    bank = np.zeros((10, 32, 32, 16), dtype="<i2")
    padded = np.zeros((outputs, 512), dtype="<i2")
    padded[:, :inputs] = matrix
    bank[0, :, :outputs, :] = padded.reshape(outputs, 32, 16).transpose(1, 0, 2)
    return bank


def feature_view(buffer, groups):
    """Y, group, X, lane view into the padded 15-row DMA region."""
    return np.ndarray((15, groups, 15, 32), dtype="<i2", buffer=buffer,
                      strides=(groups * 1408, 1408, 64, 2))


def input_map(pixels):
    count, channels = pixels.shape
    if pixels.dtype != np.dtype("<i2") or not (1 <= count <= 225 and 1 <= channels <= 512):
        raise ValueError("Expected at most 225 positions and 512 int16 channels")
    padded = np.zeros((225, 512), dtype="<i2")
    padded[:count, :channels] = pixels
    raw = bytearray(15 * 16 * 1408)
    feature_view(raw, 16)[:] = padded.reshape(15, 15, 16, 32).transpose(0, 2, 1, 3)
    return raw


def simulate_projection(raw, bank, bias, shift, count, channels):
    # Decode the submitted bytes, then compute with wide accumulators. Bias
    # scale, rounding and accumulator width are candidate arithmetic.
    samples = feature_view(raw, 16).transpose(0, 2, 1, 3).reshape(225, 512)
    matrix = bank[0, :, :len(bias), :].transpose(1, 0, 2).reshape(len(bias), 512)
    acc = samples[:count, :channels].astype(np.int64) @ matrix[:, :channels].astype(np.int64).T
    scaled = np.rint(np.ldexp((acc + bias).astype(np.float64), -shift))
    return np.clip(scaled, -32768, 32767).astype("<i2")


class MatrixGraph:
    """Lower each trained convolution to patch extraction and pointwise projection."""

    def __init__(self, layers):
        self.layers = []
        for weights, bias in layers:
            shift = int(np.floor(np.log2(32767 / np.max(np.abs(weights)))))
            quantized = np.rint(np.ldexp(weights.astype(np.float64), shift)).astype("<i2")
            outputs, inputs, kernel, _ = weights.shape
            bank = weight_bank(quantized.reshape(outputs, -1))
            self.layers.append((bank, np.rint(np.ldexp(bias.astype(np.float64), shift + ACTIVATION_BITS)).astype(np.int64),
                                shift, kernel, inputs * kernel * kernel))

    def run_layer(self, index, src):
        bank, bias, shift, kernel, channels = self.layers[index]
        height, width = src.shape[1:]
        radius = kernel // 2
        padded = np.pad(src, ((0, 0), (radius, radius), (radius, radius)))
        windows = sliding_window_view(padded, (kernel, kernel), axis=(1, 2))
        patch = windows.transpose(1, 2, 0, 3, 4).reshape(height * width, channels)
        result = np.empty((len(patch), len(bias)), dtype="<i2")
        for start in range(0, len(patch), 225):
            block = patch[start:start+225]
            result[start:start+len(block)] = simulate_projection(
                input_map(block), bank, bias, shift, len(block), channels)
        return result.T.reshape(len(bias), height, width)

    def run(self, image):
        src = np.clip(np.rint(image * ACTIVATION_SCALE), -32768, 32767).astype("<i2")
        skip = self.run_layer(0, src)
        stem = np.maximum(self.run_layer(1, src), 0)
        value = stem
        for index in range(2, 7):
            value = np.maximum(self.run_layer(index, value), 0)
        residual = np.clip(value.astype(np.int32) + stem, -32768, 32767).astype("<i2")
        value = np.clip(self.run_layer(7, residual).astype(np.int32) + skip, -32768, 32767)
        height, width = image.shape[1:]
        rgb = value.reshape(3, 2, 2, height, width).transpose(0, 3, 1, 4, 2)
        return rgb.reshape(3, height*2, width*2).astype(np.float32) / ACTIVATION_SCALE


def calibration(weights, image):
    """One terminal-stage job with the first trained body kernel and labelled taps."""
    from dml_m5_fixture import unpack_layers
    layers, model_hash = unpack_layers(weights.read_bytes())
    if model_hash != "425c028035895fb722382e838159e547cf16ad6be2541f85d1caad3e6d05bcfd":
        raise ValueError("Unexpected folded SESR-M5 model")
    graph = MatrixGraph(layers)
    rgb = np.frombuffer(image.read_bytes(), dtype="<f4").reshape(3, 128, 128)
    if not np.isfinite(rgb).all() or rgb.min() < 0 or rgb.max() > 1:
        raise ValueError("Expected a normalized 128 by 128 planar RGB tile")
    stem = np.maximum(graph.run_layer(1, np.rint(rgb*ACTIVATION_SCALE).astype("<i2")), 0)
    windows = sliding_window_view(stem, (3, 3), axis=(1, 2))
    patches = np.zeros((225, 144), dtype="<i2")
    patches[-30:] = windows[:, 60:62, 55:70].transpose(1, 2, 0, 3, 4).reshape(30, 144)
    rng = np.random.default_rng(147)
    patches[-60:-30] = rng.integers(-2048, 2049, (30,144), dtype=np.int16)
    bank, _, shift, _, _ = graph.layers[2]
    for lane, channel in enumerate([0,1,15,16,31,32,63,127,143], 16):
        bank[0, channel//16, lane, channel%16] = 1 << 12
    payload = bank.tobytes()[:9*1024]
    raw = input_map(patches)
    # All nonzero feature rows reside beyond the weight bank and both YC planes.
    tail = bytes(raw[11*22528:])
    assert not any(raw[:11*22528]) and len(tail) == 4*22528
    matrix = bank[0, :, :25].transpose(1,0,2).reshape(25,512)
    dots = patches.astype(np.int64) @ matrix[:, :144].astype(np.int64).T
    return payload, tail, dots, {"sourceSha256": model_hash, "sha256": sha256(payload).hexdigest(),
        "inputSha256": sha256(raw).hexdigest(), "tileSha256": sha256(image.read_bytes()).hexdigest(),
        "trialLayout": "16 trained outputs and nine routing controls in group zero",
        "weightFractionBits": shift}


def compare_camera_samples(tensor, reference):
    """Fit gain on the first 15 random inputs, test the other 45 independently."""
    measured = np.frombuffer(tensor, "<i2").reshape(225, 10, 25)[:, 0].astype(np.float64)
    dots = np.frombuffer(reference, "<i8").reshape(225, 25).astype(np.float64)
    if np.any(dots[:-60]) or np.any(measured[:-60] != measured[0]):
        raise ValueError("Zero-input positions do not give a constant per-lane baseline")
    centered = measured - measured[0]
    train = slice(-60, -45)
    denom = np.sum(dots[train]**2, axis=0)
    if np.any(denom == 0):
        raise ValueError("Missing calibration input for an output lane")
    gain = np.sum(dots[train]*centered[train], axis=0)/denom
    err = np.max(np.abs(centered[-45:] - dots[-45:]*gain), axis=0)
    # A flat/saturated trace cannot establish signed linear behaviour.
    spans = np.ptp(centered[-45:], axis=0)
    matched = (gain > 0) & (spans >= 8) & (err <= 2)
    return {"lanes_matching_affine_response": int(matched.sum()), "lanes": 25,
            "trained_lanes_matched": int(matched[:16].sum()),
            "routing_lanes_matched": int(matched[16:].sum()),
            "baseline": measured[0].tolist(), "gain": gain.tolist(),
            "held_out_max_error": err.tolist(), "all_matched": bool(matched.all())}
