"""Export fixed-shape FP32 graphs from the trained crop candidates."""

import argparse
from pathlib import Path
from types import MethodType

import onnxruntime as ort
import numpy as np
from PIL import Image, ImageOps
import torch
from torch.nn import functional as F

from compare_pretrained import echo_light_graph, sesr_m5_graph


class Candidate(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, image):
        return self.model(image)


def fixed_context(module, x):
    step = module.down_scale
    pooled = module.dw_conv(F.max_pool2d(x, step, step))
    variance = torch.var(x, dim=(-2, -1), keepdim=True)
    context = module.gelu(module.conv_1(pooled * module.alpha + variance * module.belt))
    return x * F.interpolate(context, scale_factor=step, align_corners=False, mode="bilinear")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--photo", type=Path, required=True)
    parser.add_argument("--model", choices=["m5", "echo"])
    parser.add_argument("--tile", type=int, default=32)
    parser.add_argument("--origin", nargs=2, type=int, metavar=("X", "Y"))
    args = parser.parse_args()
    if not 16 <= args.tile <= 128 or args.tile % 8:
        parser.error("--tile must be a multiple of eight between 16 and 128")
    args.out.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(4)
    with Image.open(args.photo) as source:
        photo = ImageOps.exif_transpose(source).convert("RGB")
        if min(photo.size) < args.tile:
            parser.error("The photo must contain a full benchmark tile")
        x, y = args.origin if args.origin is not None else ((n-args.tile)//2 for n in photo.size)
        if not (0 <= x <= photo.width-args.tile and 0 <= y <= photo.height-args.tile):
            parser.error("The benchmark tile must fit within the source image")
        patch = photo.crop((x, y, x+args.tile, y+args.tile))
    rgb = np.array(patch, dtype=np.float32).transpose(2, 0, 1)[None] / 255
    np.ascontiguousarray(rgb, dtype="<f4").tofile(args.out/"image.f32")
    image = torch.from_numpy(rgb)
    models = {}
    if args.model in (None, "m5"):
        models["m5"] = sesr_m5_graph(args.models/"sesr-m5.pth")
    if args.model in (None, "echo"):
        echo = models["echo"] = echo_light_graph(args.models)
        with torch.inference_mode():
            reference = echo(image)
            for module in echo.modules():
                if type(module).__name__ == "GCE":
                    module.forward = MethodType(fixed_context, module)
            torch.testing.assert_close(echo(image), reference, rtol=1e-5, atol=2e-6)
    for name, model in models.items():
        path = args.out/f"{name}.onnx"
        with torch.inference_mode():
            torch.onnx.export(Candidate(model).eval(), image, str(path), opset_version=17,
                              dynamo=False, input_names=["image"], output_names=["enhanced"])
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
        options.optimized_model_filepath = str(args.out/f"{name}-basic.onnx")
        ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


if __name__ == "__main__":
    main()
