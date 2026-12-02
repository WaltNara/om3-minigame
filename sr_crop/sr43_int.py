"""Model format and NumPy reference for the OM-3 signed INT8 worker."""

from dataclasses import dataclass
import struct

import numpy as np


VARIANTS = {"compact": (24, 4), "standard": (32, 6), "large": (48, 8)}
HEADER = struct.Struct("<4s3I")


def layer_shapes(width, blocks):
    """Yield weights in output, height, width, input order."""
    inner = width // 2
    yield width, 3, 3, 9
    for _ in range(blocks):
        yield inner, 1, 1, width
        yield inner, 3, 3, inner
        yield width, 1, 1, inner
    yield 16, 3, 3, width


def padded(channels):
    return (channels + 15) & ~15


@dataclass
class Layer:
    weights: np.ndarray
    bias: np.ndarray
    shift: int


@dataclass
class Model:
    width: int
    blocks: int
    layers: list

    @property
    def halo(self):
        return self.blocks + 2

    def workspace(self, width, height):
        return width * height * (padded(self.width) + 2*padded(self.width//2))

    def encode(self):
        data = bytearray(HEADER.pack(b"SR43", 1, self.width, self.blocks))
        for layer, shape in zip(self.layers, layer_shapes(self.width, self.blocks), strict=True):
            data += struct.pack("<I", layer.shift)
            data += layer.bias.astype("<i4").tobytes()
            weights = np.zeros((*shape[:3], padded(shape[-1])), dtype=np.int8)
            weights[..., :shape[-1]] = layer.weights
            data += weights.tobytes()
        return bytes(data)

    @classmethod
    def decode(cls, data):
        if len(data) < HEADER.size:
            raise ValueError("Missing model header")
        magic, version, width, blocks = HEADER.unpack_from(data)
        if (magic, version) != (b"SR43", 1) or (width, blocks) not in VARIANTS.values():
            raise ValueError("Unsupported INT8 model")
        layers = []
        offset = HEADER.size
        for shape in layer_shapes(width, blocks):
            outputs, kh, kw, inputs = shape
            stored = padded(inputs)
            end = offset + (1 + outputs)*4 + outputs*kh*kw*stored
            if end > len(data):
                raise ValueError("Truncated model layer")
            shift = struct.unpack_from("<I", data, offset)[0]
            bias = np.frombuffer(data, dtype="<i4", count=outputs, offset=offset+4)
            if shift > 30 or np.any((bias < -(1 << 30)) | (bias > (1 << 30))):
                raise ValueError("Invalid fixed-point coefficients")
            weights = np.frombuffer(data, dtype=np.int8, count=outputs*kh*kw*stored,
                                    offset=offset+(1+outputs)*4)
            weights = weights.reshape(outputs, kh, kw, stored)[..., :inputs]
            layers.append(Layer(weights, bias, shift))
            offset = end
        if offset != len(data):
            raise ValueError("Unexpected data after last model layer")
        return cls(width, blocks, layers)


def convolution(source, layer, minimum=-128, skip=None):
    height, width, _ = source.shape
    outputs, kernel, _, _ = layer.weights.shape
    radius = kernel//2
    source = np.pad(source.astype(np.int32), ((radius, radius), (radius, radius), (0, 0)))
    acc = np.broadcast_to(layer.bias, (height, width, outputs)).copy()
    weights = layer.weights.astype(np.int32)
    for y in range(kernel):
        for x in range(kernel):
            acc += source[y:y+height, x:x+width] @ weights[:, y, x].T
    if layer.shift:
        half = 1 << (layer.shift-1)
        acc = np.sign(acc) * ((np.abs(acc) + half) >> layer.shift)
    if skip is not None:
        acc += skip
    return acc.clip(minimum, 127).astype(np.int8)


def infer(luma, model):
    height, width = luma.shape
    if min(height, width) < 3 or height % 3 or width % 3:
        raise ValueError("Expected positive image dimensions divisible by three")
    height, width = height//3, width//3
    source = luma.reshape(height, 3, width, 3).transpose(0, 2, 1, 3).reshape(height, width, 9)
    feature = convolution(source.astype(np.int16) - 128, model.layers[0])
    for i in range(1, len(model.layers)-1, 3):
        inner = convolution(feature, model.layers[i], minimum=0)
        inner = convolution(inner, model.layers[i+1], minimum=0)
        feature = convolution(inner, model.layers[i+2], skip=feature)
    out = convolution(feature, model.layers[-1])
    return out.reshape(height, width, 4, 4).transpose(0, 2, 1, 3).reshape(height*4, width*4)
