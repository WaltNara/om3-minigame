"""Run the register-addressed stages against the ARM guest's actual DMA bytes."""

import struct
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def execute(regs, memory, control, bank_window, count, bias_shift, fault=None):
    def addr(bus, size):
        if 0xa0f98000 <= bus and bus + size <= 0xa103e800:
            return control + bus - 0xa0f98000
        if 0xa0a90000 <= bus and bus + size <= 0xa0ac4000:
            return bank_window + bus - 0xa0a90000
        raise ValueError(f"Unreserved DML span at {bus:#x}, {size} bytes")

    assert 1 <= count <= regs[0x20] <= 5
    for i in range(count):
        base = 0x400 + i * 256
        get = lambda off: regs[base + off]
        h, w = divmod(get(0x6c), 65536)
        row_bytes = get(0x4c) * 16
        assert get(0x28)*16 == row_bytes and get(0x60) == get(0x6c)
        assert get(0x84) == 0 and get(0x94) == 0x10033
        assert get(0x04) == get(0x08) == 65535
        relu = all(get(off) >> 16 == 0 and get(off+4) == 0 for off in range(0x9c,0xbc,8))
        if not relu:
            assert all(get(off) >> 16 == get(off) % 65536 and get(off+4) == 65536
                       for off in range(0x9c,0xbc,8))
        assert all(get(off) >> 16 == get(off) % 65536 and get(off+4) == 65536
                   for off in range(0xbc,0xdc,8))
        size = h * row_bytes
        source = np.frombuffer(memory.read(addr(get(0x20)*16,size),size),"<i2").reshape(h,-1,32)[:,:w,:16]
        bank = np.frombuffer(memory.read(addr(get(0x34)*16,9216),9216),"<i2").reshape(3,3,32,16)
        bias = np.array(struct.unpack("<16h",memory.read(addr(get(0x38)*16,32),32)))
        padded = np.pad(source,((1,1),(1,1),(0,0)))
        patches = sliding_window_view(padded,(3,3),axis=(0,1)).transpose(0,1,3,4,2)
        dot = patches.reshape(-1,144).astype("f8") @ bank[:,:,:16].transpose(0,1,3,2).reshape(144,16)
        # Contiguous signed lanes observed on E147. The worker verifies scale
        # and bias-plus-convolution before accepting the full-chain reference.
        output = np.zeros((h,row_bytes//64,32),dtype="<i2")
        output[:,:w,:16] = np.floor(dot/32768 + np.ldexp(bias.astype("f8"),-bias_shift)).clip(
            0 if relu else -32768,32767).astype("<i2").reshape(h,w,16)
        if i == 2 and fault == "stage":
            output[24,24,5] ^= 1024
        if i == 0 and fault == "preflight":
            output[h//2,w//2,5] ^= 1024
        if i+1==count and fault in ("invalid-negative","invalid-saturated"):
            output[h//2,w-1,15]=-32768 if fault=="invalid-negative" else 32767
        target = addr(get(0x44)*16,size)
        if fault == "untouched":
            continue
        data = output.tobytes()
        memory.write(target,data[:row_bytes*6] if fault == "partial" else data)
