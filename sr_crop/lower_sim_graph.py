"""Lower the two fixed FP32 ONNX graphs to freestanding ARM benchmark inputs."""

import argparse
from collections import Counter
from math import prod
from pathlib import Path

import numpy as np
import onnx
from onnx import helper, numpy_helper, shape_inference
import onnxruntime as ort


def stride_for(shape, other, axis):
    dim = axis - len(shape) + len(other)
    if dim < 0 or other[dim] == 1:
        return 0
    if other[dim] != shape[axis]:
        raise ValueError("Incompatible broadcast shapes")
    return prod(other[dim+1:])


class Lowering:
    def __init__(self, path):
        model = shape_inference.infer_shapes(onnx.load(path), strict_mode=True)
        self.graph = model.graph
        self.shapes = {
            v.name: tuple(d.dim_value for d in v.type.tensor_type.shape.dim)
            for v in (*self.graph.input, *self.graph.value_info, *self.graph.output)
        }
        self.constants = {v.name: numpy_helper.to_array(v) for v in self.graph.initializer}
        self.references = {}
        self.params = bytearray()
        self.slots = []
        self.offset = self.padding = 0
        self.lines = []
        self.used = Counter(name for node in self.graph.node for name in node.input)
        self.gelu = self.find_gelu()

    def find_gelu(self):
        producers = {node.output[0]: node for node in self.graph.node}
        fused = {}
        for i, node in enumerate(self.graph.node):
            if node.op_type != "Mul" or node.input[1] not in self.constants:
                continue
            if self.constants[node.input[1]].shape or self.constants[node.input[1]] != .5:
                continue
            chain = [node]
            cursor = node.input[0]
            for op, index in (("Mul", 1), ("Add", 0), ("Erf", 0), ("Div", 0)):
                parent = producers.get(cursor)
                if parent is None or parent.op_type != op or self.used[cursor] != 1:
                    break
                chain.append(parent)
                cursor = parent.input[index]
            if len(chain) != 5 or chain[1].input[0] != cursor:
                continue
            one = self.constants.get(chain[2].input[1])
            root = self.constants.get(chain[4].input[1])
            if one is None or root is None or one.shape or root.shape or one != 1 or not np.isclose(root, 2**.5):
                continue
            # Keep fan-out and allocation accounting correct for the fused input.
            self.used[cursor] += 1
            fused[i] = cursor
            skipped = {part.output[0] for part in chain[1:]}
            for j, part in enumerate(self.graph.node):
                if part.output[0] in skipped:
                    fused[j] = None
        return fused

    def constant(self, array):
        offset = len(self.params) // 4
        self.params.extend(np.asarray(array, dtype="<f4").tobytes())
        return f"(weights+{offset})"

    def ref(self, name):
        if name not in self.references:
            self.references[name] = self.constant(self.constants[name])
        return self.references[name]

    def shape(self, name):
        return self.constants[name].shape if name in self.constants else self.shapes[name]

    def allocate(self, name):
        if name in self.references:
            return self.ref(name)
        size = prod(self.shape(name))
        if not size:
            raise ValueError(f"Unresolved shape of {name}")
        for slot in self.slots:
            if slot[0] is None and slot[2] == size:
                slot[0] = name
                offset = slot[1]
                break
        else:
            offset = self.offset
            self.offset += size
            self.slots.append([name, offset, size])
        self.references[name] = f"(arena+{offset})"
        return self.ref(name)

    def binary(self, a, b, dst, shape, op):
        ashape, bshape = self.shape(a), self.shape(b)
        dims = tuple(i for i, n in enumerate(shape) if n > 1)
        # Collapse axes across which each input is either contiguous or constant.
        groups = []
        for i in dims:
            strides = [stride_for(shape, s, i) for s in (ashape, bshape, shape)]
            if groups and all(old == new*shape[i] for old, new in zip(groups[-1][1], strides)):
                groups[-1] = (groups[-1][0]*shape[i], strides)
            else:
                groups.append((shape[i], strides))
        offsets = ["+".join(f"i{k}*{ss[j]}" for k, (_, ss) in enumerate(groups) if ss[j]) or "0"
                   for j in range(3)]
        loop = " ".join(f"for (unsigned i{k}=0;i{k}<{n};++i{k})" for k, (n, _) in enumerate(groups))
        aa, bb, dd = offsets
        return f"{loop} {dst}[{dd}]={self.ref(a)}[{aa}]{op}{self.ref(b)}[{bb}];"

    def emit(self, node, output):
        names = list(node.input)
        attr = {a.name: helper.get_attribute_value(a) for a in node.attribute}
        op = node.op_type
        dst = output[0]
        shape = self.shape(node.output[0])
        length = prod(shape)
        if op in ("Add", "Sub", "Mul", "Div"):
            return self.binary(*names, dst, shape, dict(Add="+", Sub="-", Mul="*", Div="/")[op])
        src = self.ref(names[0])
        _, channels, height, width = self.shape(names[0])
        if op == "Conv":
            _, outputs, _, _ = shape
            ky, kx = attr["kernel_shape"]
            if (kx != ky or attr.get("strides") != [1, 1] or attr.get("dilations") != [1, 1]
                    or attr.get("pads") != [kx//2]*4 or (height, width) != shape[-2:]):
                raise ValueError(f"Unsupported convolution {attr}")
            if kx > 1:
                self.padding = max(self.padding, channels*(height+kx-1)*(width+kx-1))
            bias = self.ref(names[2]) if len(names) == 3 else "0"
            return (f"conv({src},{self.ref(names[1])},{bias},{dst},scratch,"
                    f"{width},{height},{channels},{outputs},{kx},{attr['group']});")
        if op == "Relu":
            return f"for(unsigned i=0;i<{length};++i) {dst}[i]={src}[i]>0?{src}[i]:0;"
        if op == "BatchNormalization":
            scale, bias, mean, var = (self.constants[n] for n in names[1:])
            mult = scale / np.sqrt(var + attr["epsilon"])
            add = bias - mean*mult
            m, a = self.constant(mult), self.constant(add)
            return (f"for(unsigned c=0;c<{channels};++c) for(unsigned i=0;i<{width*height};++i) "
                    f"{dst}[c*{width*height}+i]={src}[c*{width*height}+i]*{m}[c]+{a}[c];")
        if op == "ReduceMean" and attr["axes"] == [-2, -1]:
            return (f"for(unsigned c=0;c<{channels};++c) {{ float sum=0;"
                    f"for(unsigned i=0;i<{width*height};++i) sum+={src}[c*{width*height}+i];"
                    f"{dst}[c]=sum/{width*height}.0f; }}")
        if op == "MaxPool" and attr["kernel_shape"] == attr["strides"] == [8, 8] and not any(attr["pads"]):
            return f"max_pool({src},{dst},{channels},{width},{height},8);"
        if op == "Resize" and attr["mode"] == b"linear" and attr["coordinate_transformation_mode"] == b"half_pixel":
            return f"resize_linear({src},{dst},{channels},{width},{height},{shape[-1]},{shape[-2]});"
        if op == "Split" and attr["axis"] == 1:
            body, offset = [], 0
            for name, dest in zip(node.output, output, strict=True):
                size = prod(self.shape(name))
                body.append(f"memcpy({dest},{src}+{offset},{size}*sizeof(float));")
                offset += size
            return " ".join(body)
        if op == "Concat" and attr["axis"] == 1:
            body, offset = [], 0
            for name in names:
                size = prod(self.shape(name))
                body.append(f"memcpy({dst}+{offset},{self.ref(name)},{size}*sizeof(float));")
                offset += size
            return " ".join(body)
        if op == "DepthToSpace" and attr == {"blocksize": 2, "mode": b"CRD"}:
            return (f"for(unsigned c=0;c<{shape[1]};++c) for(unsigned y=0;y<{height};++y) "
                    f"for(unsigned x=0;x<{width};++x) for(unsigned p=0;p<4;++p) "
                    f"{dst}[((c*{height}+y)*2+p/2)*{width*2}+x*2+p%2]="
                    f"{src}[((c*4+p)*{height}+y)*{width}+x];")
        raise ValueError(f"Unsupported operator {op} {attr}")

    def free(self, names):
        for name in names:
            self.used[name] -= 1
            if self.used[name] == 0:
                for slot in self.slots:
                    if slot[0] == name:
                        slot[0] = None
                        break

    def write(self, directory):
        input_name = self.graph.input[0].name
        output_name = self.graph.output[0].name
        for name in (input_name, output_name):
            shape = self.shape(name)
            if len(shape) != 4 or shape[:2] != (1, 3) or not all(shape):
                raise ValueError(f"Expected a fixed single RGB tile, got {shape}")
        self.references.update({input_name: "image", output_name: "enhanced"})
        for i, node in enumerate(self.graph.node):
            if i not in self.gelu or self.gelu[i] is not None:
                output = [self.allocate(name) for name in node.output]
                if i in self.gelu:
                    name = self.gelu[i]
                    src = self.ref(name)
                    size = prod(self.shape(name))
                    line = (f"for(unsigned i=0;i<{size};++i) {output[0]}[i]="
                            f"{src}[i]*0.5f*(1.0f+erff({src}[i]*0.7071067811865475f));")
                    self.free([name])
                else:
                    line = self.emit(node, output)
                self.lines.append("    " + line)
            self.free(node.input)
        (directory/"weights.f32").write_bytes(self.params)
        header = "\n".join([
            "#include \"sim_graph_kernels.h\"",
            f"unsigned image_values(void) {{return {prod(self.shape(input_name))};}}",
            f"unsigned enhanced_values(void) {{return {prod(self.shape(output_name))};}}",
            f"unsigned weight_values(void) {{return {len(self.params)//4};}}",
            f"unsigned workspace_values(void) {{return {self.offset+self.padding};}}",
            "void sr_graph(const float *image,const float *weights,float *enhanced,float *arena)",
            "{", f"    float *scratch=arena+{self.offset};", *self.lines, "}", "",
        ])
        (directory/"graph.c").write_text(header, encoding="utf-8")

    def convolution_macs(self):
        return sum(prod(self.shape(node.output[0])) * prod(self.shape(node.input[1])[1:])
                   for node in self.graph.node if node.op_type == "Conv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    lower = Lowering(args.graph)
    lower.write(args.out)
    src = lower.graph.input[0].name
    patch = np.fromfile(args.image, dtype="<f4").reshape(lower.shape(src))
    session = ort.InferenceSession(str(args.graph), providers=["CPUExecutionProvider"])
    reference = session.run(None, {src: patch})[0]
    if not np.isfinite(reference).all():
        raise ValueError("Reference output contains nonfinite values")
    reference.astype("<f4").tofile(args.out/"reference.f32")
    patch.tofile(args.out/"image.f32")
    (args.out/"workspace.txt").write_text(str(lower.offset+lower.padding), encoding="ascii")
    print(f"{lower.convolution_macs():,} convolution MACs, "
          f"{4*(lower.offset+lower.padding):,} activation and padding bytes")


if __name__ == "__main__":
    main()
