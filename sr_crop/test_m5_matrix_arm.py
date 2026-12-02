"""Execute the ARM tile object; model the synchronous DML projection callback."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC, UC_ARM_REG_LR,
                               UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                               UC_ARM_REG_R3, UC_ARM_REG_SP)

from arm_tile import load_worker, STOP, PAGE, IN, OUT, WORK, STACK, FENCE
from dml_matrix import MatrixGraph, simulate_projection, feature_view
from dml_m5_fixture import unpack_layers


def run(graph, build):
    obj = build/"config-arm/m5_matrix.o"
    elf = build/"matrix-tile.elf"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "arm-linux-musleabihf",
                    "-mcpu=cortex_a15", "-static", "-Wl,-e,m5_matrix_tile",
                    str(obj), "-x","c","-", "-lm", "-o", str(elf)], check=True,
                   input=b"int main(void) { return 0; }\n")
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    entry = load_worker(uc, elf.read_bytes())
    layers, model_hash = unpack_layers((graph/"weights.f32").read_bytes())
    model = MatrixGraph(layers)
    tile = np.fromfile(graph/"image.f32", "<f4").reshape(3,128,128)
    reference = model.run(tile).astype("<f4").tobytes()
    for address, size in [(STOP,PAGE), (IN,0x40000), (OUT,0xd0000), (WORK,0x300000), (STACK,0x10000)]:
        uc.mem_map(address,size)
    callback = STOP+16
    uc.mem_write(callback, bytes.fromhex("1eff2fe1"))  # ARM bx lr
    uc.mem_write(WORK, struct.pack("<II",callback,0))
    uc.mem_write(IN, tile.tobytes())
    uc.reg_write(UC_ARM_REG_C1_C0_2, 0xf00000)
    uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
    calls = 0
    def projection(cpu, pc, size, user):
        nonlocal calls
        index = cpu.reg_read(UC_ARM_REG_R1)
        count = cpu.reg_read(UC_ARM_REG_R2)
        assert (index,count) == (calls//73, 184 if calls%73 == 72 else 225)
        calls += 1
        if cancel and calls == 74:
            cpu.reg_write(UC_ARM_REG_R0, 0xffffffff)
            return
        source = cpu.mem_read(cpu.reg_read(UC_ARM_REG_R3), 15*16*1408)
        dest, = struct.unpack("<I",cpu.mem_read(cpu.reg_read(UC_ARM_REG_SP),4))
        bank,bias,shift,_,channels = model.layers[index]
        projected = simulate_projection(source, bank, bias, shift, count, channels)
        output = bytearray(15*10*1408)
        p = np.arange(count)
        feature_view(output,10)[p//15,0,p%15,:len(bias)] = projected
        cpu.mem_write(dest, bytes(output))
        cpu.reg_write(UC_ARM_REG_R0, 1)
    uc.hook_add(UC_HOOK_CODE,projection,begin=callback,end=callback)
    blank = bytes([0xa5])*len(reference)
    for cancel in (True,False):
        calls = 0
        uc.mem_write(OUT, FENCE+blank+FENCE)
        for reg,val in [(UC_ARM_REG_SP,STACK+0xff00),(UC_ARM_REG_LR,STOP),(UC_ARM_REG_R0,WORK),
                        (UC_ARM_REG_R1,IN),(UC_ARM_REG_R2,OUT+len(FENCE))]:
            uc.reg_write(reg,val)
        uc.emu_start(entry, STOP, timeout=120_000_000)
        assert uc.reg_read(UC_ARM_REG_PC)==STOP
        assert uc.reg_read(UC_ARM_REG_R0)==(0xffffffff if cancel else 1)
        assert calls == (74 if cancel else 584)
        assert uc.mem_read(OUT,len(reference)+2*len(FENCE)) == FENCE+(blank if cancel else reference)+FENCE
    report = {"arm_object_sha256":sha256(obj.read_bytes()).hexdigest(),"model_sha256":model_hash,
              "output_sha256":sha256(reference).hexdigest(),"submissions":calls,
              "cancelled_in_second_layer":True,"projection_arithmetic":"host candidate int16"}
    (build/"arm-replay.json").write_text(json.dumps(report,indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph",type=Path)
    parser.add_argument("build",type=Path)
    args = parser.parse_args()
    run(args.graph,args.build)
