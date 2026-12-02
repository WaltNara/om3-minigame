"""One-change-at-a-time E147 convolution experiment and capture decoder."""

from pathlib import Path
import argparse
import json
import struct

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

import dml_chain as chain

CONTROL = 0xa0f98000
WINDOW = 0xa0a90000
PITCH = 8704
TEMP_BANK = 0xa0fd0000
FAILED_CHAIN_MAP_B = 0xa0feb080
FAILED_CHAIN_BANK = 0xa0a90080
FAILED_CHAIN_ROWS = 38


def cases(control, relocated=False):
    """Keep later stages disabled and test each change against its predecessor."""
    chain_regs=chain.registers(control) if relocated else chain.registers(control,rows=FAILED_CHAIN_ROWS,
                               maps=(chain.MAPS[0],FAILED_CHAIN_MAP_B),bank=FAILED_CHAIN_BANK,
                               bank_stride=chain.BANK_BYTES)
    values = control.copy()
    result = []

    def add(name, changes=None, **settings):
        previous = result[-1] if result else dict(weights="original", bias=False, relu=False,
                                                   alternate=False, probe=False, keep_output=False,
                                                   preload=False)
        values.update(changes or {})
        result.append(dict(previous, name=name, regs=values.copy(), **settings))

    add("camera_control")
    add("rescaled_weights", weights="rescaled")
    add("signed_bias", bias=True)
    curve = {r: chain_regs[r] for r in range(0x49c, 0x4bc, 4)}
    add("relu_curve", curve, relu=True)
    if relocated:
        add("output_address", {0x444: chain_regs[0x444]})
    else:
        add("temporary_weights", {0x434: TEMP_BANK >> 4})
        add("output_address", {0x444: FAILED_CHAIN_MAP_B >> 4})
        add("final_weights", {0x434: FAILED_CHAIN_BANK >> 4})
    add("input_address", {r: chain.MAPS[0] >> 4 for r in (0x24, 0x30, 0x420)})
    add("parameter_address", {0x438: chain.PARAM >> 4})
    add("box_address", {0x1118: chain_regs[0x1118]})
    add("strip_height", {r: chain_regs[r] for r in (0x78, 0x414, 0x460, 0x46c)})
    if relocated:
        if any(chain_regs[r]!=v for r,v in values.items() if r < 0x500 and r != 0x20):
            raise ValueError("The one-stage settings differ from production")
        add("later_weight_bytes",preload=True)
        add("populated_stages",chain_regs | {0x20:1},alternate=True)
        add("bias_probe",probe=True)
        add("after_bias_probe",probe=False,keep_output=True)
    for experiment in result:
        r = experiment["regs"]
        n = (r[0x46c] >> 16)*PITCH
        intervals = sorted([(r[0x420]*16-128,r[0x420]*16+n+128),
                            (r[0x444]*16-128,r[0x444]*16+n+128),
                            (r[0x434]*16,r[0x434]*16+chain.BANK_BYTES),
                            (r[0x438]*16,r[0x438]*16+128),
                            (r[0x1118]*16,r[0x1118]*16+9*16)])
        for a,b in intervals:
            if not (CONTROL+0xf80 <= a < b <= chain.SHARED_END or WINDOW <= a < b <= WINDOW+0x34000):
                raise ValueError(f"{experiment['name']} has an out-of-bounds DMA interval")
        if any(b>c for (_,b),(c,_) in zip(intervals,intervals[1:])):
            raise ValueError(f"{experiment['name']} overlaps two live DMA intervals")
    return result


def table(experiments, lookup, lengths):
    control = experiments[0]["regs"]
    keys = sorted({r for e in experiments if not e["alternate"] for r,v in e["regs"].items()
                   if v != control[r]})
    offsets = [sum(lengths[:lookup[r][0]])+lookup[r][1] for r in keys]
    return (struct.pack(f"<{len(keys)+1}I", *offsets, 0xffffffff) +
            b"".join(struct.pack(f"<{len(keys)}I", *(e["regs"][r] for r in keys)) for e in experiments),
            len(keys))


def reference(source, weights, bias, relu):
    patches = sliding_window_view(np.pad(source, ((1,1),(1,1),(0,0))),(3,3),axis=(0,1))
    dot = patches.reshape(-1,144).astype("f8") @ weights.reshape(16,144).T
    return np.clip(np.floor(dot/32768).reshape(source.shape)+bias,0 if relu else -32768,32767).astype("<i2")


def write_header(path, experiments, layers):
    original = layers[2][0]
    bits = int(np.floor(np.log2(32767/np.abs(original).max())))
    original = np.rint(np.ldexp(original.astype("f8"),bits)).astype("<i2")
    trained = chain.lower(layers)[1]
    transformed,bias = trained[0]
    seed = chain.seeded(FAILED_CHAIN_ROWS)
    with path.open("w",encoding="utf-8") as f:
        bank = np.zeros((9,32,16),dtype="<i2")
        banks=[("original",original),("rescaled",transformed)]
        if any(e["alternate"] for e in experiments):
            banks.extend((f"stage_{i}",w) for i,(w,_) in enumerate(trained[1:],1))
        for name, kernel in banks:
            bank[:,:16] = kernel.transpose(2,3,0,1).reshape(9,16,16)
            f.write(f"static const int16_t experiment_{name}[] = {{\n")
            for row in bank.reshape(-1,16):
                f.write("    "+", ".join(map(str,row))+",\n")
            f.write("};\n")
        f.write("static const int16_t experiment_bias[16] = {"+", ".join(map(str,bias))+"};\n")
        if len(banks)>2:
            f.write("#define EXPERIMENT_ALTERNATE 1\n")
            f.write(f"enum {{ experiment_bank_stride={chain.BANK_STRIDE}, "
                    f"experiment_bias_stride={chain.BIAS_STRIDE} }};\n")
            f.write("static const int16_t *const experiment_later_banks[] = {"
                    "experiment_stage_1,experiment_stage_2,experiment_stage_3,experiment_stage_4};\n")
            f.write("static const int16_t experiment_later_bias[4][16] = {\n")
            for _,b in trained[1:]:
                f.write("    {"+", ".join(map(str,b))+"},\n")
            f.write("};\n")
        f.write("static const struct experiment_case {\n"
                "    const char *name; uint32_t input, output, weights, params, box, hash;\n"
                "    unsigned rows, rescaled, bias, probe, keep_output, preload; uint32_t row_hash[38];\n"
                "} experiment_cases[] = {\n")
        results = {}
        for e in experiments:
            r=e["regs"]
            rows=r[0x46c] >> 16
            rescaled=e["weights"]=="rescaled"
            if e["probe"]:
                c=np.arange(16)
                offset=np.where(c%8,(8+c%8)*64,32)*np.where(c<8,1,-1)
                x=np.arange(chain.WIDTH)
                dot=np.where(x<chain.WIDTH//3,0,np.where(x<2*chain.WIDTH//3,64,-64))
                expected=np.broadcast_to(np.maximum(dot[:,None]+offset,0),(rows,chain.WIDTH,16))
            else:
                expected=reference(seed[:rows],transformed if rescaled else original,bias if e["bias"] else 0,e["relu"])
            total=chain.checksum(expected)
            row_hash=[chain.checksum(row) for row in expected]
            addr=[r[k]*16 for k in (0x420,0x444,0x434,0x438,0x1118)]
            f.write(f'    {{"{e["name"]}",'+",".join(hex(a) for a in (*addr,total))+
                    f",{rows},{int(rescaled)},{int(e['bias'])},{int(e['probe'])},{int(e['keep_output'])},{int(e['preload'])},{{"+
                    ",".join(map(hex,row_hash))+"}},\n")
            results[e["name"]] = dict(hash=f"{total:08x}", rows=rows)
        f.write("};\n")
    return results


def analyse(data, expected):
    start, end = b"M5DMLAB1\n", b"END M5DMLAB1\n"
    text, marker, _ = data.partition(end)
    if not text.startswith(start) or not marker:
        raise ValueError("Missing complete M5DMLAB1 capture")
    names=list(expected)+["repeat_control"]
    records=[]
    lines=text.decode("ascii").splitlines()[1:]
    if not 1<=len(lines)<=len(names):
        raise ValueError("Unexpected number of physical case records")
    for line, name in zip(lines,names):
        row=dict(token.split("=",1) for token in line.split())
        model=expected["camera_control" if name=="repeat_control" else name]
        if row["case"]!=name or row["expected"]!=model["hash"]:
            raise ValueError(f"Unexpected hardware case or reference for {name}")
        row["matches_reference"]=(row["status"]=="1" and row["observed"]==row["expected"]
                                  and row["bad_rows"]=="0" and int(row["written"])==model["rows"]*128*16)
        records.append(row)
    if len(lines)!=len(names) and records[-1]["status"]=="1":
        raise ValueError("Experiment ended without the repeated control or a transport error")
    return dict(control_passed=records[0]["matches_reference"],
                control_repeat_passed=len(lines)==len(names) and records[-1]["matches_reference"],
                first_mismatch=next((r["case"] for r in records if not r["matches_reference"]),None),
                cases=records)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture",type=Path)
    parser.add_argument("build_metadata",type=Path)
    args=parser.parse_args()
    manifest=json.loads(args.build_metadata.read_bytes())
    print(json.dumps(analyse(args.capture.read_bytes(),manifest["experiment_expected"]),indent=2))
