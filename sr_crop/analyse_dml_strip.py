"""Decode the physical E147 spatial qualification capture."""

import argparse
import json
from pathlib import Path
import struct

import numpy as np

from dml_m5_fixture import unpack_layers


def analyse(raw, weights=None):
    if len(raw) < 56:
        raise ValueError("Truncated DML strip header")
    (magic, job, serial, ack, irq, error, status, layer, width, rows, pitch,
     channels, count, captured) = struct.unpack_from("<14I", raw)
    if (magic != 0x3153354d or (layer, width, rows, pitch, channels, count) != (2, 128, 24, 4352, 16, 12)
            or captured not in (0, rows * pitch * 2 + 256)
            or len(raw) != 56 + count * (8 + 8 * channels) + captured):
        raise ValueError("Unexpected spatial qualification capture layout")
    header_end = 56 + 8 * count
    data_start = header_end + 8 * channels * count
    points = np.frombuffer(raw[56:header_end], "<u4").reshape(count, 2)
    if np.any(points >= (rows, width)):
        raise ValueError("Probe lies outside the strip")
    expected = np.frombuffer(raw[header_end:data_start], "<i8").reshape(count, channels)
    result = dict(job=job, serial=serial, acknowledged=ack, irq=f"0x{irq:04x}", transport_error=error,
                  submit_result=status if status < 2**31 else status - 2**32)
    if not captured:
        return dict(result, diagnosis="no acknowledged tensor")
    buffer = raw[data_start:]
    guards = [all(x == 0xa5 for x in guard) for guard in (buffer[:128], buffer[-128:])]
    full = np.frombuffer(buffer[128:-128], "<i2").reshape(rows, pitch)
    pixels = full[:, :width * 32].reshape(rows, width, 32)
    values = pixels[:, :, :channels]
    changed = values != -23131  # 0xa5a5 viewed as signed int16
    samples = values[points[:, 0], points[:, 1]]
    sample_written = changed[points[:, 0], points[:, 1]]
    fits = []
    if np.any(sample_written):
        for shift in range(28):
            prediction = np.rint(np.ldexp(expected.astype("f8"), -shift))
            delta = np.abs(prediction[sample_written] - samples[sample_written])
            fits.append((int(np.count_nonzero(delta > 1)), float(delta.max()), shift))
    best = min(fits, default=None)
    if not all(guards):
        diagnosis = "guard overwritten"
    elif np.all(full == -23131):
        diagnosis = "untouched output"
    elif not np.all(changed):
        diagnosis = "partial or differently laid out output"
    elif best and best[0] == 0:
        diagnosis = "signed samples match"
    else:
        diagnosis = "numerical mismatch"
    result = dict(result, diagnosis=diagnosis, guards_intact=guards,
                changed_samples_per_row=changed.sum(axis=(1, 2)).tolist(),
                changed_samples_per_lane=(pixels != -23131).sum(axis=(0, 1)).tolist(),
                changed_padding_words=int(np.count_nonzero(full[:, width * 32:] != -23131)),
                best_shift=best[2] if best else None,
                probes=[dict(y=int(y), x=int(x), raw=sample.tolist(), expected_dot=dot.tolist())
                        for (y, x), sample, dot in zip(points, samples, expected, strict=True)])
    if weights is not None:
        layers, model_hash = unpack_layers(weights)
        coeff, _ = layers[layer]
        shift = int(np.floor(np.log2(32767 / np.abs(coeff).max())))
        coeff = np.rint(np.ldexp(coeff.astype("f8"), shift)).astype("i8")
        state = 147
        source = np.empty((rows,width,channels),dtype="i8")
        for i in range(source.size):
            state = (state*1664525+1013904223) & 0xffffffff
            source.flat[i] = (state >> 21)-1024
        padded = np.pad(source,((1,1),(1,1),(0,0)))
        windows = np.lib.stride_tricks.sliding_window_view(padded,(3,3),axis=(0,1))
        dots = np.einsum("yxikl,oikl->yxo",windows,coeff,optimize=True)
        if not np.array_equal(dots[points[:,0],points[:,1]],expected):
            raise ValueError("Trained model and generated inputs disagree with the captured reference")
        # The 2x2 pool is forward anchored at each output pixel. At the
        # last row or column it takes a maximum over the in-bounds inputs.
        extended = np.pad(dots,((0,1),(0,1),(0,0)),constant_values=np.iinfo("i8").min)
        pooled = np.lib.stride_tricks.sliding_window_view(extended,(2,2),axis=(0,1)).max(axis=(-1,-2))
        def fit(candidate):
            delta = np.abs((candidate >> 15)-values)
            return dict(samples=delta.size, exact=int(np.count_nonzero(delta == 0)),
                        max_error=int(delta.max()))
        result.update(model_sha256=model_hash, tested_accumulator_shift=15,
                      convolution_only=fit(dots), convolution_then_max_pool_2x2=fit(pooled))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--weights", type=Path, help="Compare all samples with the trained first-layer reference")
    args = parser.parse_args()
    print(json.dumps(analyse(args.capture.read_bytes(), args.weights.read_bytes() if args.weights else None), indent=2))


if __name__ == "__main__":
    main()
