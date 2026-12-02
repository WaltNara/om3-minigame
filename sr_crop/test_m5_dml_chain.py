"""Check the strip-based SESR lowering against full-tile integer and FP32 graphs."""

import argparse
import json
from pathlib import Path

import numpy as np
from dml_chain import ROWS, lower, reference, strips
from dml_m5_fixture import conv, graph_values, unpack_layers


def evaluate(layers, image, rows=ROWS):
    initial, trained, final = lower(layers)
    skip, _, stem, _, _, _, _, fp32 = graph_values(image, layers)
    scaled = np.floor(stem.transpose(1,2,0)*initial+0.5)
    assert scaled.min() >= 0 and scaled.max() < 32767
    source = scaled.astype("<i2")
    ranges = []
    def body(x):
        for w, b in trained:
            x = reference(x,w,b)
            ranges.append(int(x.max()))
        return x
    full = body(source)
    tiled = np.empty_like(full)
    for first, top, end in strips(rows):
        result = body(source[top:top+rows])
        tiled[first:end] = result[first-top:end-top]
    assert np.array_equal(tiled,full) and max(ranges) < 32767
    residual = (tiled.astype("f4")/final.astype("f4")).transpose(2,0,1) + stem
    output = (conv(residual,layers[7])+skip).reshape(3,2,2,128,128)
    output = output.transpose(0,3,1,4,2).reshape(3,256,256)
    delta = np.clip(output,0,1)-np.clip(fp32,0,1)
    worst = float(np.max(abs(delta))*255)
    assert worst <= 3, worst
    return {"max_rgb_levels":worst,"psnr_db":float(-10*np.log10(np.mean(delta.astype("f8")**2))),
            "peak_body_word":max(ranges),"strip_samples_equal":int(full.size)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph",type=Path)
    parser.add_argument("report",type=Path)
    parser.add_argument("--adaptive",action="store_true")
    args = parser.parse_args()
    layers, sha = unpack_layers((args.graph/"weights.f32").read_bytes())
    y,x = np.indices((128,128))
    edge = np.stack([x>=63,y>=64,(x+y)>=127]).astype("f4")
    impulses = np.zeros_like(edge)
    impulses[:,[0,63,64,127],[0,64,63,127]] = 1
    cases = {"fixture":np.fromfile(args.graph/"image.f32","<f4").reshape(3,128,128),
             "checker":np.broadcast_to((x+y)%2,(3,128,128)).astype("f4"),"rgb_edges":edge,
             "impulses":impulses,"noise":np.random.default_rng(147).random((3,128,128),dtype="f4"),
             "gradient":np.stack([x/127,y/127,(x+y)/254]).astype("f4")}
    report = {"weights_sha256":sha,"cases":{name:evaluate(layers,image) for name,image in cases.items()}}
    if args.adaptive:
        report["wide_cases"]={name:evaluate(layers,image,24) for name,image in cases.items()}
    args.report.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report))
