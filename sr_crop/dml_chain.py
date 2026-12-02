"""Lower the five SESR-M5 body layers to the E147 signed shift-15 datapath."""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


WIDTH = 128
ROWS = 32
HALO = 5
PITCH = 136 * 64  # Width and byte pitch verified by the original camera capture.
MAP_BYTES = ROWS * PITCH
STRIPS_PER_TILE = 6
QUALIFICATION_REQUESTS = 3
SHARED = 0xa0f98000
SHARED_END = 0xa103e800
MAPS = (0xa0f99080, 0xa0ffa680)
BANK = 0xa0fec000  # Camera-verified first-layer coefficient address.
BANK_STRIDE = 0x3000  # Each of the five banks begins on a 4 KiB boundary.
PARAM = 0xa0a9c080
BANK_BYTES = 9 * 32 * 16 * 2
BIAS_STRIDE = 128  # Retain the tested descriptor spacing for the 16-bit lanes.
ADAPTIVE_TABLE = 0xa0ac0000


def adaptive_layouts():
    spaced = dict(rows=24,maps=(MAPS[0],0xa1009080),bank=0xa0fd0000,bank_stride=0xd000)
    return [
        dict(name="compact32",rows=ROWS,maps=MAPS,bank=BANK,bank_stride=BANK_STRIDE,bias_stride=BIAS_STRIDE),
        dict(name="bias_gap32",rows=ROWS,maps=MAPS,bank=BANK,bank_stride=BANK_STRIDE,bias_stride=0x4000),
        dict(name="weight_gap24",**spaced,bias_stride=BIAS_STRIDE),
        dict(name="both_gaps24",**spaced,bias_stride=0x4000),
    ]


def registers(single, *, rows=ROWS, maps=MAPS, bank=BANK, bank_stride=BANK_STRIDE,
              bias_stride=BIAS_STRIDE, box=PARAM+0x1000, adaptive=False):
    """Reuse the camera-verified unpooled 3x3 stage; link five private stages."""
    regs = single.copy()
    shape = rows << 16 | WIDTH
    regs.update({0x20: 5, 0x24: maps[0] >> 4, 0x30: maps[0] >> 4,
                 0x28: PITCH >> 4, 0x34: PITCH >> 4, 0x74: WIDTH, 0x78: rows,
                 0x1118: box >> 4})
    for i in range(5):
        fields = {reg - 0x400: v for reg, v in single.items() if 0x400 <= reg < 0x500}
        fields.update({0x14: shape, 0x60: shape, 0x6c: shape,
                       0x20: maps[i % 2] >> 4, 0x44: maps[1 - i % 2] >> 4,
                       0x34: (bank + i * bank_stride) >> 4, 0x38: (PARAM + i * bias_stride) >> 4})
        for offset in (0x24, 0x28, 0x48, 0x4c, 0x50):
            fields[offset] = PITCH >> 4
        # Pairs contain signed (input, output) breakpoints followed by Q16 slope.
        # Flatten all four negative segments and retain the stock positive identity.
        for offset in range(0x9c, 0xbc, 8):
            fields[offset] &= 0xffff
            fields[offset + 4] = 0
        regs.update({0x400 + 0x100 * i + k: v for k, v in fields.items()})
    spans = sorted([(p - 128, p + rows*PITCH + 128) for p in maps] +
                   [(bank+i*bank_stride,bank+i*bank_stride+BANK_BYTES) for i in range(5)] +
                   [(PARAM+i*bias_stride, PARAM+i*bias_stride+BIAS_STRIDE) for i in range(5)] +
                   ([(ADAPTIVE_TABLE,0xa0ac4000)] if adaptive else []) +
                   [
                    (regs[0x1118] << 4, (regs[0x1118] << 4) + 9 * 16)])
    if (any(end > start for (_, end), (start, _) in zip(spans, spans[1:]))
            or any(not (0xa0a90000 <= a < b <= 0xa0ac4000 or
                        SHARED+0x1000 <= a < b <= SHARED_END) for a, b in spans)):
        raise ValueError("Chain DMA spans exceed or overlap their private reservations")
    return regs


def lower(layers):
    # Positive channel scales cancel across each ReLU. Adapt the weights so
    # all five stages can retain the measured arithmetic right shift of 15.
    stem, bias = layers[1]
    maximum = np.maximum(stem, 0).astype("f8").sum((1, 2, 3)) + bias
    initial = np.floor(28000 / maximum).astype("i4")
    scale = initial
    result = []
    for weight, bias in layers[2:7]:
        coeff = weight.astype("f8") / scale[None, :, None, None]
        # Reserve 32 real activation units. A one-pixel checkerboard drives
        # the fourth ReLU beyond the 16-unit range of a 2048 scale.
        next_scale = np.minimum(1024, np.floor(0.9999 / np.abs(coeff).max((1, 2, 3)))).astype("i4")
        if next_scale.min() < 1:
            raise ValueError("Trained body cannot be represented by signed Q15 coefficients")
        q = np.rint(coeff * next_scale[:, None, None, None] * 32768)
        if np.abs(q).max() > 32767:
            raise ValueError("Weight overflow")
        result.append((q.astype("<i2"), np.rint(bias * next_scale).astype("<i4")))
        scale = next_scale
    return initial, result, scale


def reference(source, weight, bias):
    patches = sliding_window_view(np.pad(source, ((1, 1), (1, 1), (0, 0))), (3, 3), axis=(0, 1))
    # Every sum of these signed integer products is exactly representable in binary64.
    dots = patches.reshape(-1, 144).astype("f8") @ weight.reshape(16, 144).T
    return np.clip(np.floor(dots / 32768) + bias, 0, 32767).astype("<i2").reshape(source.shape)


def strips(rows=ROWS):
    first = 0
    while first < WIDTH:
        top = min(max(first-HALO,0),WIDTH-rows)
        end = top+rows if top+rows == WIDTH else top+rows-HALO
        yield first, top, end
        first = end


def seeded(rows=ROWS):
    values = np.empty((rows, WIDTH, 16), dtype="<i2")
    state = 147
    for i in range(values.size):
        state = (1664525 * state + 1013904223) & 0xffffffff
        values.flat[i] = (state >> 21) - 1024
    return values


def checksum(values):
    h = 2166136261
    for word in values.reshape(-1):
        h = ((h ^ (int(word) & 65535)) * 16777619) & 0xffffffff
    return h


def write_header(path, layers, layouts=None):
    initial, trained, final = lower(layers)
    def array(f, ctype, name, a):
        f.write(f"static const {ctype} {name}[] = {{\n")
        for row in np.array_split(a.ravel(), max(1, a.size // 16)):
            f.write("    " + ", ".join(map(str, row)) + ",\n")
        f.write("};\n")
    with path.open("w", encoding="utf-8") as f:
        array(f, "int32_t", "chain_input_scale", initial)
        array(f, "int32_t", "chain_output_scale", final)
        banks = np.zeros((5, 9, 32, 16), dtype="<i2")
        golden = []
        x = seeded()
        for i, (w, b) in enumerate(trained):
            banks[i, :, :16] = w.transpose(2, 3, 0, 1).reshape(9, 16, 16)
            x = reference(x, w, b)
            golden.append(checksum(x))
        array(f, "int16_t", "chain_weights", banks)
        array(f, "int32_t", "chain_bias", np.stack([b for _, b in trained]))
        array(f, "uint32_t", "chain_golden", np.array(golden))
        if layouts:
            f.write("static const struct chain_layout { const char *name;\n"
                    "    unsigned rows, map_a, map_b, bank, bank_stride, bias_stride;\n"
                    "    uint32_t golden[5];\n"
                    "} chain_layouts[] = {\n")
            for layout in layouts:
                rows=layout["rows"]
                x=seeded(rows)
                expected=[]
                for w,b in trained:
                    x=reference(x,w,b)
                    expected.append(hex(checksum(x)))
                a,b=layout["maps"]
                offsets=(rows,a-SHARED,b-SHARED,layout["bank"]-SHARED,
                         layout["bank_stride"],layout["bias_stride"])
                f.write(f'    {{"{layout["name"]}",'+",".join(map(str,offsets))+
                        ",{"+",".join(expected)+"}},\n")
            f.write("};\n")
            f.write(f"enum {{ chain_dma_bytes={SHARED_END-SHARED}, "
                    f"chain_table_offset={ADAPTIVE_TABLE-0xa0a90000} }};\n")
        if len(list(strips())) != STRIPS_PER_TILE:
            raise ValueError("Unexpected trained-chain strip count")
        f.write(f"enum {{ chain_width = {WIDTH}, chain_rows = {ROWS}, chain_halo = {HALO}, "
                f"chain_pitch = {PITCH // 2}, "
                f"chain_map_bytes = {MAP_BYTES}, chain_map_a = {MAPS[0]-SHARED}, "
                f"chain_map_b = {MAPS[1]-SHARED}, chain_bank = {BANK-SHARED}, "
                f"chain_bank_stride = {BANK_STRIDE}, chain_params = {PARAM-0xa0a90000}, "
                f"chain_shared_bytes = {(SHARED_END-SHARED+4095)&-4096}, "
                f"chain_param_stride = {BIAS_STRIDE} }};\n")
