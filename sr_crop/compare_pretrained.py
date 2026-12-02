"""Run the downloaded 2x checkpoints on matching patches with ONNX Runtime and PyTorch."""

import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter
import zipfile

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from skimage import data
from skimage.metrics import peak_signal_noise_ratio, structural_similarity
import torch
from torch.nn import functional as F


def onnx_model(path, *, amd=False):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def run(rgb):
        if not amd:
            return session.run(None, {name: rgb.transpose(2, 0, 1)[None] / 255})[0][0].transpose(1, 2, 0) * 255
        # AMD's export takes 56x56 NHWC BGR in [0,255]. Use eight cells
        # of context and batch tiles through its dynamic batch dimension.
        height, width = rgb.shape[:2]
        step, halo = 40, 8
        coords = [(y, x) for y in range(0, height, step) for x in range(0, width, step)]
        padded = np.pad(rgb[..., ::-1], ((halo, halo+step), (halo, halo+step), (0, 0)), mode="edge")
        patches = np.stack([padded[y:y+56, x:x+56] for y, x in coords])
        output = np.empty((height*2, width*2, 3), dtype=np.float32)
        tiles = session.run(None, {name: patches})[0]
        for (y, x), tile in zip(coords, tiles, strict=True):
            h, w = 2*min(step, height-y), 2*min(step, width-x)
            output[2*y:2*y+h, 2*x:2*x+w] = tile[16:16+h, 16:16+w, ::-1]
        return output

    return run


def sesr_m5_graph(path):
    with torch.serialization.safe_globals([torch.optim.Adam, dict, defaultdict]):
        state = torch.load(path, weights_only=True, map_location="cpu")["state_dict"]
    weights = {}
    blocks = [f"residual_block.{i}" for i in range(5)]
    for name in ["conv_first", *blocks, "conv_last"]:
        expand = state[f"{name}.conv_expand.weight"]
        squeeze = state[f"{name}.conv_squeeze.weight"][..., 0, 0]
        kernel = torch.einsum("om,mihw->oihw", squeeze, expand)
        if name in blocks:
            n = kernel.shape[0]
            kernel[:, :, 1, 1] += torch.eye(n)
        weights[name] = (kernel, state[f"{name}.conv_squeeze.bias"], kernel.shape[-1]//2)

    def conv(x, name):
        weight, bias, pad = weights[name]
        return F.conv2d(x, weight, bias, padding=pad)

    def run(x):
        skip = F.conv2d(x, state["anchor.net.weight"], state["anchor.net.bias"])
        first = conv(x, "conv_first").relu()
        hidden = first
        for name in blocks:
            hidden = conv(hidden, name).relu()
        return F.pixel_shuffle(conv(hidden+first, "conv_last")+skip, 2)

    return run


def echo_light_graph(directory):
    with zipfile.ZipFile(directory/"echosr-source.zip") as source:
        member, = [name for name in source.namelist() if name.endswith("/basicsr/archs/EchoSR_arch.py")]
        arch = source.read(member)
    expected = "fd942d4ce7931e223c703d84a1366fb2490b469b030c35a45ff51d52041d1706"
    if sha256(arch).hexdigest() != expected:
        raise ValueError("EchoSR architecture differs from the revision used for this comparison")
    code = arch.decode()
    # Load the upstream architecture without BasicSR's training registry.
    # DropPath is identity in eval, and the checkpoint supplies initializers.
    code = code.replace("import tqdm\n", "").replace("@ARCH_REGISTRY.register()\n", "")
    code = code.replace("from basicsr.utils.registry import ARCH_REGISTRY\n", "")
    code = code.replace("from timm.models.layers import DropPath, to_2tuple, trunc_normal_\n", """
trunc_normal_ = nn.init.trunc_normal_
def to_2tuple(value):
    return tuple(value) if isinstance(value, (tuple, list)) else (value, value)
def DropPath(_probability):
    return nn.Identity()
""")
    namespace = {"__name__": "echosr_arch"}
    exec(compile(code, "EchoSR_arch.py", "exec"), namespace)
    net = namespace["EchoSR"](upscale=2, in_chans=3, img_size=72, img_range=1.,
                              d_state=16, depths=[5,5,5,5], kernel_sizes=[0,5,11,17],
                              embed_dim=60, mlp_ratio=1.5,
                              upsampler="pixelshuffledirect", resi_connection="1conv")
    weights = torch.load(directory/"echosr-light-div2k.pth", weights_only=True, map_location="cpu")
    net.load_state_dict(weights["params"], strict=True)
    return net.eval()


def torch_rgb(model):
    def run(rgb):
        with torch.inference_mode():
            x = torch.from_numpy(np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])) / 255
            return model(x)[0].permute(1, 2, 0).numpy() * 255
    return run


def degrade(reference, damaged):
    if damaged:
        reference = reference.filter(ImageFilter.GaussianBlur(1.0))
    low = reference.resize((256, 256), Image.Resampling.BICUBIC)
    if damaged:
        compressed = BytesIO()
        low.save(compressed, "JPEG", quality=70)
        low = Image.open(compressed).convert("RGB")
    return low


def score(result, reference):
    # Ignore 16 output pixels per edge to reduce boundary effects.
    a = np.asarray(result)[16:-16,16:-16]
    b = np.asarray(reference)[16:-16,16:-16]
    return peak_signal_noise_ratio(b, a, data_range=255), structural_similarity(
        b, a, channel_axis=-1, data_range=255)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--photo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(4)
    models = args.models
    runners = {
        "Lanczos": lambda x: np.asarray(Image.fromarray(x.astype(np.uint8)).resize((512,512), Image.Resampling.LANCZOS)),
        "SESR-S INT8": onnx_model(models/"sesr-s-int8.onnx", amd=True),
        "SESR-M5 FP32": torch_rgb(sesr_m5_graph(models/"sesr-m5.pth")),
        "RealPLKSR Photo": onnx_model(models/"realplksr-photo.onnx"),
        "EchoSR Light DIV2K": torch_rgb(echo_light_graph(models)),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    with Image.open(args.photo) as photo:
        photo = ImageOps.exif_transpose(photo).convert("RGB")
    references = {
        "om3-bird": photo.crop((1850,1500,2362,2012)),
        "astronaut": Image.fromarray(data.astronaut()).crop((0,0,512,512)),
        "coffee": ImageOps.fit(Image.fromarray(data.coffee()), (512,512)),
        "hubble": Image.fromarray(data.hubble_deep_field()).crop((160,180,672,692)),
    }
    for name, reference in references.items():
        if reference.size != (512,512):
            raise ValueError(name)
    examples = [
        (f"{name}-{tag}", degrade(reference, damaged), reference, tag)
        for tag, damaged in [("clean", False), ("blur-jpeg", True)]
        for name, reference in references.items()
    ]
    examples.append(("om3-native", photo.crop((2150,1580,2406,1836)), None, "native"))
    scores = defaultdict(list)
    timings = defaultdict(list)
    for name, low, reference, kind in examples:
        src = np.asarray(low, dtype=np.float32)
        folder = args.out/name
        folder.mkdir(exist_ok=True)
        low.save(folder/"input.png")
        outputs = [("Reference", reference)] if reference is not None else []
        for label, runner in runners.items():
            start = perf_counter()
            result = runner(src)
            elapsed = perf_counter()-start
            if result.shape != (512,512,3) or not np.isfinite(result).all():
                raise ValueError(f"Invalid output from {label} on {name}")
            result = Image.fromarray(np.rint(result).clip(0,255).astype(np.uint8))
            result.save(folder/(label.replace(" ", "-").lower()+".png"))
            outputs.append((label, result))
            timings[label].append(elapsed)
            if reference is not None:
                scores[(label, kind)].append(score(result, reference))
        if reference is not None:
            reference.save(folder/"reference.png")
        panel = Image.new("RGB", (512*3, 538*((len(outputs)+2)//3)), (25,25,25))
        draw = ImageDraw.Draw(panel)
        for i, (label, result) in enumerate(outputs):
            x, y = (i%3)*512, (i//3)*538
            draw.text((x+8,y+5), label, fill="white")
            panel.paste(result, (x, y+26))
        panel.save(args.out/(name+"-comparison.png"))
        print(f"Completed {name}", flush=True)
    with (args.out/"metrics.tsv").open("w", encoding="utf-8") as report:
        print("Model\tClean PSNR\tClean SSIM\tBlur/JPEG PSNR\tBlur/JPEG SSIM\tMedian CPU seconds", file=report)
        for label in runners:
            values = [*np.mean(scores[(label,"clean")],axis=0),
                      *np.mean(scores[(label,"blur-jpeg")],axis=0),
                      np.median(timings[label][1:])]
            print(label, *[f"{value:.4f}" for value in values], sep="\t", file=report)
    print((args.out/"metrics.tsv").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
