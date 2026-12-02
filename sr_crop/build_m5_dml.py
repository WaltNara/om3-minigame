"""Build the E147 Enhance DML main image and its matching ARM service."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import zipfile
import numpy as np

from dml_matrix import MatrixGraph
import dml_chain
import dml_experiment
from dml_m5_fixture import unpack_layers
from dml_probe import GROUPS, M5_WEIGHTS, decode, read_map, stock_feature_maps
from package_m5_playback import TOOL, assemble_blob, assemble_enhance
from package_m5_sd import SLOT, SQUASHFS, STOCK_UPDATER, check, compose, digest, layout, rebuild
from package_m5_testpack import keep_launcher_hash_suffix, replace_main, stock_main, verified_rootfs

HERE = Path(__file__).resolve().parent
DML_CODE = 0x60f96800
DML_BOOT_GATE = 0x60a8f740
DML_BOOT_LIMIT = 0x60a8f800
SHARED = 0x60f98000
OUT = 0x60a90000
CONTROL_BYTES = 0xa6800
OUTPUT_BYTES = 0x34000
SIGNATURE = 0x4d35444c
SPATIAL_SIGNATURE = 0x5333444c
STOCK_SHA256 = "5e8d376e9111a44ac0352f26030d7c1b17026d42c45f3600cfa02a0e8c5b7d59"
EXTRAS_SHA256 = "8bf67c77473aafecd0f6f7ef07d4e31e8aaa8a737f26ec1f87a79a6936533afa"
AIMET_LICENSE_SHA256 = "3d7f7841688ba4c69892be4df5dd7a2c114d3ac8b2113953a6e3a35d7f86c657"


def spatial_registers(values, disable_pool=False):
    # Candidate field interpretation derived from equal-sized stock stage 5.
    # Disable the box head and unused stages. All known DMA bases are private.
    layer = {reg - 0x900: value for reg, value in values.items() if 0x900 <= reg < 0xa00}
    if layer[0x94] != 0x10033 or layer[0x60] != layer[0x6c]:
        raise ValueError("Expected the stock same-size 3x3 stage")
    geometry = (24 << 16) | 128
    pitch = 136 * 64
    if pitch * 24 + 256 > OUTPUT_BYTES:
        raise ValueError("Spatial strip exceeds private DMA output")
    layer.update({
        0x04: 0xffff, 0x08: 0xffff, 0x0c: 0x10001, 0x14: geometry,
        0x20: 0xa0f99000 >> 4, 0x24: pitch >> 4, 0x28: pitch >> 4,
        0x34: 0xa0fec000 >> 4, 0x38: 0xa103d800 >> 4,
        0x44: (OUT + 0x40000080) >> 4, 0x48: pitch >> 4,
        0x4c: pitch >> 4, 0x50: pitch >> 4, 0x5c: 2,
        0x60: geometry, 0x68: 0x10001, 0x6c: geometry, 0x78: 0x20100,
    })
    # Use the stock linear activation curve as a candidate for signed readback.
    for offset in range(0x98, 0xdc, 4):
        if 0xc00 + offset in values:
            layer[offset] = values[0xc00 + offset]
    if disable_pool:
        # Stage 5 applies a forward 2x2 maximum on the body. The stock
        # stages after it have this field clear. Silicon must confirm the switch.
        if layer[0x84] != 1 or values[0xa84] != 0 or values[0xc84] != 0:
            raise ValueError("Unexpected detector pooling field")
        layer[0x84] = 0
    updates = {reg: 0 for reg in values if 0x400 <= reg < 0x1400}
    updates.update({0x400 + offset: value for offset, value in layer.items()})
    updates.update({0x20: 1, 0x24: 0xa0f99000 >> 4, 0x30: 0xa0f99000 >> 4,
                    0x28: pitch >> 4, 0x34: pitch >> 4, 0x74: 128, 0x78: 24,
                    0x1118: 0xa103c000 >> 4, 0x111c: 1})
    return updates


def write_projection_banks(path, layers, spatial):
    with path.open("x",encoding="utf-8") as f:
        f.write("/* Generated signed coefficient banks. */\n")
        entries = []
        for i,(bank,bias,shift,_,channels) in enumerate(MatrixGraph(layers).layers):
            active = bank[0,:((channels+15)//16)].ravel()
            if spatial and 2 <= i < 7:
                taps = np.zeros((9,32,16), dtype="<i2")
                taps[:,:16,:] = bank[0,:9,:16,:].transpose(1,0,2).reshape(16,16,9).transpose(2,0,1)
                active = taps.ravel()
            f.write(f"static const int16_t bank_{i}[] = {{\n")
            for start in range(0,len(active),16):
                f.write("    "+", ".join(map(str,active[start:start+16]))+",\n")
            f.write("};\n")
            entries.append(f"{{bank_{i},sizeof bank_{i},{channels},{len(bias)},{shift},"
                           "{"+", ".join(map(str,bias))+"}}")
        f.write("static const struct m5_dml_layer {\n"
                "    const int16_t *bank; unsigned bank_bytes, inputs, outputs, shift;\n"
                "    int64_t bias[16];\n"
                "} dml_layers[] = {\n    "+",\n    ".join(entries)+"\n};\n")


def build(args):
    if args.release:
        args.adaptive = True
    if args.adaptive:
        args.chain_body = True
    if args.probe_relocated and not args.experiment:
        raise ValueError("--probe-relocated requires --experiment")
    if args.experiment and args.chain_body:
        raise ValueError("Use a standalone diagnostic build for the controlled experiment")
    if args.experiment:
        args.spatial = args.spatial_disable_pool = True
    if args.chain_body:
        args.spatial = args.spatial_disable_pool = True
    if args.spatial_disable_pool and not args.spatial:
        raise ValueError("Disabling spatial pooling requires the spatial backend")
    if sha256(args.main.read_bytes()).hexdigest() != STOCK_SHA256:
        raise ValueError("Expected the stock E147 1.1 main")
    if args.extras_main and digest(args.extras_main.read_bytes()) != EXTRAS_SHA256:
        raise ValueError("Expected the verified E147 Games + ES sound main")
    args.out.mkdir(parents=True, exist_ok=False)
    raw = args.request.read_bytes()
    registers = read_map(args.register_map)
    captured = decode(raw, registers)
    values = {int(reg,16):int(value,16) for reg,value in captured["register_values"].items()}
    stock = stock_feature_maps(values)
    if (captured["present_groups"] != list(range(7)) or len(stock["feature_maps"]) != 9
            or stock["feature_maps"][-1]["input"] != 0x94e28e00
            or [values[r] for r in (0xc24,0xc28,0xc34,0xc38,0xc6c)] !=
               [0x58,0x580,0x0959be20,0x095a0f08,0xf000f]):
        raise ValueError("Expected the camera's unmodified E147 Human detector capture")

    native = {"native_start_rest":0x6082bb1e,"native_open_rest":0x6082ba1b,
              "native_close_rest":0x6082ba9d,"native_irq_enable":0x6082bbe6}
    signature = (0x4143444c if args.adaptive else 0x5845444c if args.experiment else 0x3543444c if args.chain_body else
                 SPATIAL_SIGNATURE if args.spatial else SIGNATURE)
    symbols = ["--defsym","spatial=1"] if args.spatial else []
    if args.experiment:
        control = spatial_registers(values,True)
        experiments = dml_experiment.cases(control,relocated=args.probe_relocated)
        diagnostic, words = dml_experiment.table(experiments,dict(registers),GROUPS)
        symbols += ["--defsym",f"diagnostic_count={len(experiments)}",
                    "--defsym",f"diagnostic_row_bytes={4*words}",
                    "--defsym",f"diagnostic_bytes={len(diagnostic)}"]
        if args.probe_relocated:
            alternate_index=next(i for i,e in enumerate(experiments) if e["alternate"])
            symbols += ["--defsym",f"diagnostic_alternate={alternate_index}"]
    if args.chain_body:
        group, offset = dict(registers)[0x20]
        symbols += ["--defsym",f"chain_count_offset={sum(GROUPS[:group])+offset}"]
    layouts=[]
    if args.adaptive:
        layouts=dml_chain.adaptive_layouts()
        symbols += ["--defsym",f"layout_count={len(layouts)}",
                    "--defsym",f"layout_table={dml_chain.ADAPTIVE_TABLE}",
                    "--defsym",f"layout_bytes={sum(GROUPS[:-1])}"]
    blob = assemble_blob(args.out,"m5_dml_playback.s","playback-dml",DML_CODE,"dml_tick",
                         {**native,"native_completion":0x6082bc0b,"signature":signature},
                         tuple(symbols))
    entries = dml_symbols(blob)
    code = bytearray(blob.read_bytes())
    if DML_CODE+len(code) > SHARED:
        raise ValueError("The playback service exceeds its code slot")
    # Stock detector stages 0–7 run in their own work area. The terminal
    # stage reads the private projection data and writes private results.
    changes = {
        0x24:0xa0f99000,0x30:0xa0f99000,0xc20:0xa0f99000,
        0xc34:0xa0fec000,0xc38:0xa103d800,
        0xc44:OUT+0x40000080,0xd20:OUT+0x40000080,0x1104:OUT+0x40000080,
        0x1118:0xa103c000,
    }
    lookup = dict(registers)
    groups = bytearray(raw[48:48+sum(GROUPS[:-1])])
    updates = (spatial_registers(values,args.spatial_disable_pool) if args.spatial
               else {reg: address >> 4 for reg, address in changes.items()})
    layout_regs=[]
    if args.adaptive:
        for layout in layouts:
            settings={k:v for k,v in layout.items() if k!="name"}
            layout_regs.append(dml_chain.registers(updates,adaptive=True,
                               box=dml_chain.PARAM+0x1000 if settings["bias_stride"]==dml_chain.BIAS_STRIDE
                               else 0xa0abf000,**settings))
        updates=layout_regs[0]
    elif args.chain_body:
        updates = dml_chain.registers(updates)
    for reg,value in updates.items():
        group, offset = lookup[reg]
        struct.pack_into("<I",groups,sum(GROUPS[:group])+offset,value)
    at = entries["dml_descriptor_groups"]-DML_CODE
    if code[at:at+len(groups)] != bytes(len(groups)):
        raise ValueError("Unexpected firmware descriptor allocation")
    code[at:at+len(groups)] = groups
    if args.experiment:
        at = entries["dml_diagnostic_table"]-DML_CODE
        if code[at:at+len(diagnostic)] != bytes(len(diagnostic)):
            raise ValueError("Unexpected diagnostic table allocation")
        code[at:at+len(diagnostic)] = diagnostic
    blob.write_bytes(code)
    gate = assemble_blob(args.out,"m5_dml_boot_gate.s","dml-boot-gate",DML_BOOT_GATE,"dml_boot_start",
                         {**native,"native_start_refused":0x6082bb38, **{
                             name: entries[name] for name in (
                                 "dml_stock_open","dml_stock_close","dml_stock_start","dml_irq_mode")},
                          "signature":signature})
    if DML_BOOT_GATE+gate.stat().st_size > DML_BOOT_LIMIT:
        raise ValueError("DML boot gates exceed the stock stage-4 load extent")
    gate_entries = dml_symbols(gate)
    release_layout = next(i for i, layout in enumerate(layouts)
                          if layout["name"] == "weight_gap24") if args.release else None
    config_path = assemble_enhance(args.out,args.main,parent=args.extras_main,dml=entries,
                                   release=args.release)
    config = json.loads(config_path.read_bytes())
    config.update(dmlCaptureAddress=DML_CODE,dmlCapture=blob.name,dmlEntries=entries,
                  dmlBootGateAddress=DML_BOOT_GATE,dmlBootGate=gate.name,dmlBootEntries=gate_entries,
                  dmlOutputAddress=OUT,dmlOutput="dml-output.bin",
                  dmlSharedAddress=SHARED,dmlShared="dml-shared.bin",
                  dmlSignature=signature,dmlSpatial=args.spatial,dmlChain=args.chain_body)
    if args.chain_body:
        config.update(dmlChainRequests=dml_chain.STRIPS_PER_TILE,
                      dmlChainQualification=dml_chain.QUALIFICATION_REQUESTS)
    if args.adaptive:
        config.update(dmlAdaptive=True,dmlChainQualification=8)
    if args.release:
        config.update(dmlRelease=True, dmlChainQualification=5)
    if args.experiment:
        config["dmlExperiment"] = len(experiments)+1
        config["dmlExperimentRelocated"] = args.probe_relocated
    output=bytearray(OUTPUT_BYTES)
    if args.adaptive:
        table_at=dml_chain.ADAPTIVE_TABLE-(OUT+0x40000000)
        if table_at+len(layout_regs)*len(groups)>len(output):
            raise ValueError("Adaptive descriptor table exceeds the reserved output overlay")
        for i,regs in enumerate(layout_regs):
            variant=bytearray(groups)
            for reg,value in regs.items():
                group,offset=lookup[reg]
                struct.pack_into("<I",variant,sum(GROUPS[:group])+offset,value)
            at=table_at+i*len(groups)
            output[at:at+len(groups)]=variant
    (args.out/config["dmlOutput"]).write_bytes(output)
    shared=bytearray(CONTROL_BYTES)
    struct.pack_into("<I",shared,0,signature)
    if args.probe_relocated:
        assert [0x80+sum(GROUPS[:i]) for i in range(7)] == [0x80,0x288,0x540,0xa08,0xa3c,0xd7c,0xf1c]
        end=0x80+len(groups)
        if end>0xf80:
            raise ValueError("Alternate request would overlap the input guard")
        shared[0x80:end]=groups
        for reg,value in experiments[alternate_index]["regs"].items():
            group,offset=lookup[reg]
            struct.pack_into("<I",shared,0x80+sum(GROUPS[:group])+offset,value)
    (args.out/config["dmlShared"]).write_bytes(shared)
    for name, site, expected in [
            ("start",0x6082bb19,"92ba00c81c"),
            ("open",0x6082ba15,"fcdc48038098"),
            ("close",0x6082ba97,"fcce00000008")]:
        jump = b"\xdc"+struct.pack("<i",gate_entries[f"dml_boot_{name}"]-site)
        jump += b"\xcb"*(len(bytes.fromhex(expected))-len(jump))
        config["patches"].append(dict(address=site,expected=expected,bytes=jump.hex()))
    irq = 0x6082bbe0
    jump = b"\xdc"+struct.pack("<i",gate_entries["dml_boot_irq"]-irq)+b"\xcb"
    config["patches"].append(dict(address=irq,expected="fcccffff0000",bytes=jump.hex()))
    # This image segment has its own load-end getter.
    config["patches"].append(dict(address=0x60045e94,expected="00f8a860",
                                  bytes=struct.pack("<I",OUT+OUTPUT_BYTES).hex()))
    config_path.write_text(json.dumps(config,indent=2)+"\n",encoding="utf-8")
    # The output buffer ends below the bridge. The input, bank, control,
    # detector output and zero parameters end below the next stock bytes.
    if OUT+OUTPUT_BYTES > 0x60ad8000 or SHARED+CONTROL_BYTES > 0x6103f000:
        raise ValueError("Playback DMA allocations collide with the loaded image")
    subprocess.run([sys.executable,HERE/"build_image.py","--parent",args.extras_main or args.main,
                    "--config",config_path,"--out",args.out/"image"],check=True)

    layers, model_hash = unpack_layers(args.weights.read_bytes())
    if model_hash != M5_WEIGHTS:
        raise ValueError("Expected the folded SESR-M5 checkpoint")
    experiment_expected = {}
    if args.experiment:
        weights = args.out/"m5_dml_experiment.inc"
        experiment_expected = dml_experiment.write_header(weights,experiments,layers)
    elif args.chain_body:
        weights = args.out/"m5_dml_chain.inc"
        dml_chain.write_header(weights,layers,layouts)
    else:
        weights = args.out/"m5_dml_weights.inc"
        write_projection_banks(weights, layers, args.spatial)
    subprocess.run([sys.executable,HERE/"build_m5_jpeg.py","--graph",args.graph,"--playback-service",
                    "--dml-weights",weights,"--platform","arm","--platform","host","--out",args.out,
                    *(["--dml-spatial"] if args.spatial else []),
                    *(["--dml-chain"] if args.chain_body else []),
                    *(["--dml-experiment"] if args.experiment else []),
                    *(["--dml-adaptive"] if args.adaptive else []),
                    *(["--release-layout",str(release_layout)] if args.release else [])],check=True)
    (args.out/"dml-build.json").write_text(json.dumps({
        "request_sha256":sha256(raw).hexdigest(),"weights_sha256":model_hash,
        "worker_sha256":sha256((args.out/"M5PLAY.BIN").read_bytes()).hexdigest(),
        "spatial":args.spatial,
        "spatial_disable_pool":args.spatial_disable_pool,
        "release_layout":release_layout,
        "experiment_expected":experiment_expected,
        "experiments":experiments if args.experiment else [],
        "adaptive_layouts":[dict(layout,requests=len(list(dml_chain.strips(layout["rows"]))),
                                 regs={r:regs.get(r,v) for r,v in values.items()})
                            for layout,regs in zip(layouts,layout_regs,strict=True)],
        "register_updates":updates if args.spatial else changes,
        "submitted_registers":{reg:updates.get(reg,value) for reg,value in values.items()} if args.spatial else {},
    },indent=2)+"\n",encoding="utf-8")


def dml_symbols(blob):
    symbols = subprocess.check_output([TOOL/"binutils/nm-new.exe",blob.with_suffix(".elf")],text=True)
    return {name:int(address,16) for address,name in re.findall(r"^([a-f0-9]+) T (dml_\w+)$",symbols,re.M)}


def bundle(args):
    image_manifest = json.loads((args.build/"image/image.json").read_bytes())
    check(any(section["name"] == "dmlBootGate" and section["address"] == DML_BOOT_GATE
              and 0 < section["bytes"] <= DML_BOOT_LIMIT-DML_BOOT_GATE
              for section in image_manifest["sections"]),
          "DML updater is missing the stage-4 gates required by CPU 3 startup")
    main = (args.build/"image/main.bin").read_bytes()
    worker = (args.build/"M5PLAY.BIN").read_bytes()
    weights = args.weights.read_bytes()
    stock = args.stock.read_bytes()
    replay_path = args.build/"playback/emulator.json"
    native_path = args.build/"dml-native.json"
    replay = json.loads(replay_path.read_bytes())
    native = json.loads(native_path.read_bytes())
    rejection_path = args.build/"playback/dml-rejection.json"
    check(digest(stock) == STOCK_UPDATER and digest(weights) == M5_WEIGHTS,"Wrong stock updater or model")
    config = json.loads((args.build/"enhance.json").read_bytes())
    spatial = config.get("dmlSpatial",False)
    chained = config.get("dmlChain",False)
    experiment = config.get("dmlExperiment",0)
    adaptive = config.get("dmlAdaptive",False)
    release = config.get("dmlRelease",False)
    requests = dml_chain.STRIPS_PER_TILE
    qualification = dml_chain.QUALIFICATION_REQUESTS
    chain_files = {}
    if experiment:
        build_path = args.build/"dml-build.json"
        fault_path = args.build/"playback/dml-experiment-fault.json"
        boot_path = args.build/"boot/boot-native.json"
        cancel_path = args.build/"menu/cancel-then-crop.json"
        boot = json.loads(boot_path.read_bytes())["images"]["spatial"]
        cancel = json.loads(cancel_path.read_bytes())
        fault = json.loads(fault_path.read_bytes())
        good = replay["armDml"]
        check(boot["main_sha256"] == cancel["mainSha256"] == digest(main)
              and boot["stock_dml_init_and_power_cycle_after_stage6"]
              and boot["cpu3_before_stage6"]["continuedPastDmlInit"]
              and cancel["phaseAfter"] == 0 and len(cancel["submitted"]) == 1
              and native["experimentDescriptorsVerified"]
              and good["dml_submissions"] == fault["dml_submissions"] == experiment
              and good["dml_release_requests"] == fault["dml_release_requests"] == 1
              and fault["worker_sha256"] == digest(worker)
              and good["control_capture_sha256"] == fault["control_capture_sha256"]
              == "c24ba0f70d71f691cba96aefb001a6a976c14b99557b5fc9e8b12c01cec397ed"
              and all(r["experiment"]["control_passed"] and r["experiment"]["control_repeat_passed"]
                      for r in (good,fault))
              and good["experiment"]["first_mismatch"] is None
              and fault["experiment"]["first_mismatch"]
              == ("strip_height" if config.get("dmlExperimentRelocated") else "relu_curve"),
              "The controlled DML experiment, injected mismatch or boot and menu replay failed")
        for name,path in (("boot-native.json",boot_path),("cancel-then-crop.json",cancel_path),
                          ("experiment.json",build_path),("experiment-fault.json",fault_path)):
            chain_files["evidence/"+name] = path.read_bytes()
    else:
        rejection = json.loads(rejection_path.read_bytes())
        chain_files["evidence/dml-rejection.json"] = rejection_path.read_bytes()
        check(rejection["worker_sha256"] == digest(worker)
              and (spatial or rejection["rejected_incompatible_arithmetic"] is True)
              and rejection["output_bytes"] == 0,"Missing rejection replay for the packaged worker")
    if release:
        check(args.extras is not None and args.rebuild_rootfs_tools is not None,
              "Release requires the Extras base and SquashFS tools")
        check(all(marker not in worker for marker in
                  (b"M5_EVENT_LOG", b"M5_DML_CAPTURE", b"M5ADAPT1", b"PERF job="))
              and b"M5SAVE.BIN" not in (args.build/"trace.bin").read_bytes(),
              "Release contains test-only logging")
        build = json.loads((args.build/"dml-build.json").read_bytes())
        boot = json.loads((args.build/"boot/boot-native.json").read_bytes())["images"]["spatial"]
        stack = json.loads((args.build/"native-stack.json").read_bytes())
        quality = json.loads((args.build/"quality.json").read_bytes())
        watchdog = json.loads((args.build/"watchdog.json").read_bytes())
        cancel = json.loads((args.build/"menu/cancel-then-crop.json").read_bytes())
        mode = build["release_layout"]
        selected = build["adaptive_layouts"][mode]
        count = config["dmlChainQualification"]
        per_tile = selected["requests"]
        good = replay["armDml"]
        check(boot["main_sha256"] == stack["mainSha256"] == watchdog["mainSha256"]
              == cancel["mainSha256"] == digest(main)
              and boot["stock_dml_init_and_power_cycle_after_stage6"]
              and boot["cpu3_before_stage6"]["continuedPastDmlInit"]
              and stack["nativeKernelAllocatedStack"] and stack["nativeTaskReused"]
              and cancel["phaseAfter"] == 0 and len(cancel["submitted"]) == 1
              and native["adaptiveDescriptorsVerified"] and native["chainCountsVerified"]
              and native["stockRequestRefusedDuringLease"]
              and any(c["acknowledged"] == count+432*per_tile and c["reason"] == 0
                      for c in watchdog["cases"])
              and selected["name"] == "weight_gap24"
              and quality["weights_sha256"] == digest(weights)
              and len(quality["wide_cases"]) >= 6
              and all(case["strip_samples_equal"] == 262144 and case["max_rgb_levels"] <= 3
                      for case in quality["wide_cases"].values())
              and replay["nativeDiagnosticWritesAbsent"] and replay["lateProgressIgnored"]
              and good["diagnostic_files_absent"] and good["selected_layout"] == mode
              and good["dml_release_requests"] == good["fallback_reason"] == 0
              and good["dml_submissions"] == count+4*per_tile
              and good["output_sha256"] ==
                  "5288f87a19ef76e49258ea8150978f0b78cfd8412e9e52109d36b182dce7f890"
              and good["packed_input_sha256"] ==
                  "1c64ebdde2d339ce4d6600056dde63fab6daf6db1be6a605dca7eb1892763fb8",
              "Release boot, fixed-layout output parity, progress, or stock Crop replay failed")
        for case,reason,jobs in (("fallback",12,2),("slow",9,count+per_tile)):
            report = json.loads((args.build/f"playback/{case}.json").read_bytes())
            check(report["worker_sha256"] == digest(worker) and report["diagnostic_files_absent"]
                  and report["dml_release_requests"] == 1 and report["fallback_reason"] == reason
                  and report["dml_submissions"] == jobs
                  and report["output_sha256"] == good["reference_sha256"],
                  f"Release {case} replay did not return the CPU reference")
        for case,lane in (("dml-rejection",None),("invalid-negative","negative"),
                          ("invalid-saturated","saturated")):
            report = json.loads((args.build/f"playback/{case}.json").read_bytes())
            check(report["worker_sha256"] == digest(worker) and report["diagnostic_files_absent"]
                  and report["invalid_lane"] == lane and report["rejected_mid_render"]
                  and report["output_bytes"] == 0 and report["dml_submissions"] == count+per_tile+1,
                  f"Release {case} replay did not safely abort")
    if adaptive and not release:
        build_path=args.build/"dml-build.json"
        boot_path=args.build/"boot/boot-native.json"
        watchdog_path=args.build/"watchdog.json"
        cancel_path=args.build/"menu/cancel-then-crop.json"
        quality_path=args.build/"quality.json"
        boot=json.loads(boot_path.read_bytes())["images"]["spatial"]
        watchdog=json.loads(watchdog_path.read_bytes())
        cancel=json.loads(cancel_path.read_bytes())
        quality=json.loads(quality_path.read_bytes())
        good=replay["armDml"]
        check(boot["main_sha256"] == watchdog["mainSha256"] == cancel["mainSha256"] == digest(main)
              and boot["stock_dml_init_and_power_cycle_after_stage6"]
              and boot["cpu3_before_stage6"]["continuedPastDmlInit"]
              and native["adaptiveDescriptorsVerified"] and native["chainCountsVerified"]
              and cancel["phaseAfter"]==0 and len(cancel["submitted"])==1
              and any(c["acknowledged"]==26+432*9 and c["reason"]==0 for c in watchdog["cases"])
              and quality["weights_sha256"]==digest(weights)
              and all(len(quality[name])>=6 and all(v["strip_samples_equal"]==262144
                      and v["max_rgb_levels"]<=3 for v in quality[name].values())
                      for name in ("cases","wide_cases"))
              and good["adaptive"] and good["selected_layout"]==0 and good["fallback_reason"]==0
              and good["dml_submissions"]==32 and rejection["rejected_mid_render"]
              and rejection["dml_submissions"]==15,
              "Adaptive firmware did not pass boot, allocation, seam, playback or failure replays")
        for case,mode,reason,jobs in (("bias",1,0,35),("weights",2,0,50),("both",3,0,53),
                                      ("all",-1,12,14),("stage",1,0,37),("speed",0,9,14)):
            data=(args.build/f"playback/adaptive-{case}.json").read_bytes()
            test=json.loads(data)
            check(test["worker_sha256"]==digest(worker) and test["selected_layout"]==mode
                  and test["fallback_reason"]==reason and test["dml_submissions"]==jobs
                  and test["dml_release_requests"]==int(reason!=0),
                  f"Adaptive {case} replay did not pass")
            chain_files[f"evidence/adaptive-{case}.json"]=data
        baseline_path=args.build/"playback/previous-tile-io.json"
        baseline=json.loads(baseline_path.read_bytes())
        optimized=json.loads((args.build/"playback/adaptive-weights.json").read_bytes())
        check(baseline["worker_sha256"] ==
              "9a8ee2d266d15485bc9473c2ba0b7cf7b7c470794075435210d0671048610236"
              and baseline["weights_sha256"]==optimized["weights_sha256"]==digest(weights)
              and baseline["selected_layout"]==optimized["selected_layout"]==2
              and baseline["packed_input_sha256"]==optimized["packed_input_sha256"]
              and baseline["output_sha256"]==optimized["output_sha256"],
              "The new tile transfers differ from those of the camera-tested worker")
        chain_files["evidence/previous-tile-io.json"]=baseline_path.read_bytes()
        for fault in ("negative","saturated"):
            data=(args.build/f"playback/adaptive-invalid-{fault}.json").read_bytes()
            test=json.loads(data)
            check(test["worker_sha256"]==digest(worker) and test["invalid_lane"]==fault
                  and test["rejected_mid_render"] and test["output_bytes"]==0
                  and test["dml_submissions"]==15,
                  f"Adaptive {fault} lane rejection failed")
            chain_files[f"evidence/adaptive-invalid-{fault}.json"]=data
        for name,path in (("boot-native.json",boot_path),("watchdog.json",watchdog_path),
                          ("cancel-then-crop.json",cancel_path),("quality.json",quality_path),
                          ("adaptive-layouts.json",build_path)):
            chain_files["evidence/"+name]=path.read_bytes()
    if spatial and not experiment and not adaptive:
        boot_path = args.build/"boot/boot-native.json"
        boot = json.loads(boot_path.read_bytes())["images"]["spatial"]
        fallback_path = args.build/"playback/dml-fallback.json"
        fallback = json.loads(fallback_path.read_bytes())
        watchdog_path = args.build/"watchdog.json"
        watchdog = json.loads(watchdog_path.read_bytes())
        cancel_path = args.build/"menu/cancel-then-crop.json"
        cancel = json.loads(cancel_path.read_bytes())
        for case, expected in (("untouched","untouched output"),
                               ("partial","partial or differently laid out output")):
            report = json.loads((args.build/f"playback/dml-{case}.json").read_bytes())
            check(report["capture_diagnosis"] == expected and report["worker_sha256"] == digest(worker),
                  f"Missing matching {case} DMA replay for the packaged worker")
        check(boot["main_sha256"] == digest(main)
              and boot["stock_dml_init_and_power_cycle_after_stage6"]
              and boot["cpu3_before_stage6"]["continuedPastDmlInit"]
              and native["spatialRegistersVerified"] and native["spatialReleaseVerified"]
              and replay["armDml"]["dml_submissions"] == (qualification+4*requests if chained else 125)
              and fallback["used_a53_fallback"] and fallback["dml_release_requests"] == 1
              and fallback["worker_sha256"] == digest(worker)
              and replay["armDml"]["capture_diagnosis"] == "signed samples match"
              and fallback["capture_diagnosis"] == "numerical mismatch"
              and watchdog["mainSha256"] == cancel["mainSha256"] == digest(main)
              and any(case["acknowledged"] == (qualification+432*requests if chained else 12965) and case["reason"] == 0
                      for case in watchdog["cases"])
              and cancel["phaseAfter"] == 0 and len(cancel["submitted"]) == 1
              and rejection["rejected_mid_render"]
              and rejection["dml_submissions"] == (qualification+requests+1 if chained else 36),
              "The spatial build must pass boot, strip, fallback and mid-render rejection replays")
        if chained:
            quality = json.loads((args.build/"quality.json").read_bytes())
            check(quality["weights_sha256"] == digest(weights) and len(quality["cases"]) >= 6
                  and all(v["strip_samples_equal"] == 262144 and v["max_rgb_levels"] <= 3
                          for v in quality["cases"].values())
                  and native["chainCountsVerified"] and replay["armDml"]["chain"]
                  and replay["armDml"]["fallback_reason"] == 0 and fallback["fallback_reason"] == 8,
                  "Five-stage descriptor, boundary parity or real-weight replay failed")
            chain_files["evidence/quality.json"] = (args.build/"quality.json").read_bytes()
            for case, reason, jobs in (("speed",9,qualification+requests),
                                       ("bias",0,qualification+4*requests),("first",10,2)):
                data = (args.build/f"playback/dml-{case}.json").read_bytes()
                report = json.loads(data)
                check(report["worker_sha256"] == digest(worker) and report["fallback_reason"] == reason
                      and report["dml_submissions"] == jobs,"Timing or calibrated bias regression failed")
                chain_files[f"evidence/dml-{case}.json"] = data
    check(replay["mainSha256"] == native["mainSha256"] == digest(main)
          and replay["armDml"]["worker_sha256"] == digest(worker)
          and replay["armDml"]["weights_sha256"] == digest(weights)
          and replay["armDml"]["max_byte_error"] <= 3
          and all(replay[key] is True for key in ("recorderWroteFile","playbackSelectedCopy",
              "originalBytesPreserved","imagePoolCommit","nativeBarClearedOnSuccess"))
          and all(native[key] is True for key in ("nativeDriverUsed","secondEditCompleted",
              "completionPolledWithoutStockIrq","existingOwnerPreserved","timeoutReleasedEngine")),
          "The firmware and worker must pass the DML playback and native driver replays")
    args.out.mkdir(parents=True,exist_ok=False)
    if release:
        license_file = args.parent.read_bytes()
        check(digest(license_file) == AIMET_LICENSE_SHA256,"Expected the AIMET license")
        install_worker = worker
        launcher_name = "m5_playback_release.sh"
    else:
        with zipfile.ZipFile(args.parent) as archive:
            old_worker = archive.read("card/OM3MOD/SR/M5PLAY.BIN")
            license_file = archive.read("AIMET-LICENSE.md")
        install_worker = keep_launcher_hash_suffix(worker,old_worker)
        launcher_name = "m5_playback_start.sh"
    # Verify the small hash trailer is outside all bytes loaded by ELF.
    phoff = struct.unpack_from("<I",worker,28)[0]
    phsize, phnum = struct.unpack_from("<HH",worker,42)
    loaded = [struct.unpack_from("<8I",worker,phoff+i*phsize) for i in range(phnum)]
    check(install_worker.startswith(worker) and all(h[1]+h[4] <= len(worker) for h in loaded if h[0] == 1),
          "The packaged worker changed its executable contents")
    loader = (HERE/launcher_name).read_bytes().replace(b"\r\n",b"\n")
    loader = loader.replace(b"@WORKER@",digest(install_worker).encode()).replace(b"@MODEL@",M5_WEIGHTS.encode())
    if release:
        check(all(marker not in loader for marker in
                  (b"M5EVENT.TXT", b"M5DMLSR.BIN", b"M5SAVE.BIN", b"deadline 900")),
              "Release launcher contains diagnostic staging or a worker session limit")
    stock_body,_,_ = layout(stock)
    original = bytes(stock_body[SQUASHFS:SQUASHFS+SLOT])
    del stock_body
    if args.rebuild_rootfs_tools:
        length, = struct.unpack_from("<Q",original,40)
        timestamp, = struct.unpack_from("<I",original,8)
        check(original[:4] == b"hsqs" and 0 < length <= SLOT,"Invalid stock filesystem")
        rootfs = rebuild(original[:length],loader,args.rebuild_rootfs_tools.resolve(),args.out.resolve(),timestamp)
    else:
        rootfs = verified_rootfs(args.parent,digest(args.parent.read_bytes()),loader,install_worker,weights,args.out,args.extractor)
    extras_files = {}
    base = stock
    if args.extras:
        with zipfile.ZipFile(args.extras) as extras:
            base = extras.read("card/DCOLYMP/E1479999.BIN")
            extras_files = {name:extras.read(name) for name in (
                "card/OM3MOD/GUIDES.BIN","card/OM3MOD/LABELS.BIN","card/OM3MOD/TONES.BIN")}
        check(image_manifest["parent_sha256"] == EXTRAS_SHA256,"The replay did not use the Extras parent")
        extras_path = args.build/"menu/combined.json"
        extras_report = json.loads(extras_path.read_bytes())
        check(extras_report["mainSha256"] == digest(main) and extras_report["checks"]["pass"] is True,
              "Missing Games + ES Sound replay for this image")
        extras_files["evidence/combined.json"] = extras_path.read_bytes()
    old_main = stock_main(base)
    check(digest(old_main) == image_manifest["parent_sha256"],"Updater base differs from the replayed build")
    updater = replace_main(compose(base,stock,rootfs,original),old_main,main)
    body,_,_ = layout(updater)
    check(body[SQUASHFS:SQUASHFS+SLOT] == rootfs.ljust(SLOT,b"\0"),"Updater filesystem differs from verification")
    readme = """# OM-3 E147 1.1 Enhance 2× DML development build

Copy the contents of `card/` to a test SD card to stage the E147 1.1 updater.
Keep `OM3MOD/SR/` on the card after installation. The restore directory
contains the official E147 updater. In playback open a landscape JPEG, select
**JPEG Edit → Enhance 2×**, set the crop with either dial, and confirm.
The camera writes a new JPEG after the worker returns a complete output.

The simulator used a model for the DML accumulator and the JPEG encoder. The
firmware checks the accelerator's arithmetic before accepting the output of
each layer. If that check fails, Enhance ends without a new JPEG.
"""
    if spatial:
        readme = readme.replace("If that check fails, Enhance ends without a new JPEG.",
            "A detected numerical mismatch on the calibration or first tile selects A53 before output. "
            "A transport error aborts the edit. Keep the restore updater available for this development build. "
            "The physical layout, arithmetic and speed of the spatial descriptor remain to be measured. "
            "After the first Enhance attempt, leave the camera awake for 20 seconds. Collect "
            "OM3MOD/SR/M5DMLSR.BIN and M5EVENT.TXT. The capture holds the first spatial qualification "
            "output, its completion status and expected probe values.")
    if adaptive:
        readme = readme[:readme.index("The simulator used")] + (
            "This build tests later weights and later biases separately. It qualifies the first "
            "passing DML layout with all five layers, then compares the same image tile with A53. "
            "It saves with A53 when every tested layout fails numerically or when A53 wins the comparison. "
            "A transport fault stops the edit before the JPEG is written.\n\n"
            "Run one smallest-crop Enhance edit, then wait 30 seconds before turning off the camera. "
            "M5DMLSR.BIN contains a record beginning with M5ADAPT1 and ending with END M5ADAPT1. "
            "M5EVENT.TXT records the first-tile comparison and which backend saved the image.\n")
    elif chained:
        readme = readme[:readme.index("The simulator used")] + (
            "This development build runs all five SESR-M5 body convolutions in each DML request. "
            "Six overlapping full-width strips cover one 128 × 128 tile. The worker checks the physical bias and "
            "ReLU response, then checks the first trained stage in isolation. It "
            "verifies the trained chain and compares the first real tile to A53 for "
            "both quality and elapsed time. It uses A53 for the edit if either comparison fails. "
            "A transport error aborts the edit. Physical chain performance is awaiting measurement.\n\n"
            "After Enhance completes, allow 30 seconds for the card writer. M5EVENT.TXT records the "
            "matched tile timings and chosen backend. M5DMLSR.BIN is a text record of the bias probe "
            "and expected and observed stage checksums. Read the M5CHAIN3 record through END M5CHAIN3. "
            "The card relay can retain data from an older, longer record after that marker. "
            "A zero observed checksum on stages 2–3 with a successful qualification "
            "means the diagnostic prefix reruns were unnecessary on a successful qualification.\n")
    if experiment:
        readme = readme[:readme.index("The simulator used")] + (
            f"One smallest-crop Enhance run submits {experiment-1} single-layer comparisons "
            "and then repeats the camera control. Each request uses the same seeded input. "
            "The saved JPEG uses A53. Wait 30 seconds before switching off so the camera can copy "
            "M5DMLSR.BIN and M5EVENT.TXT. The experiment record begins with M5DMLAB1 and ends "
            "with END M5DMLAB1. The analysis tool accepts this capture and evidence/experiment.json.\n")
    receipt = {"updater_sha256":digest(updater),"main_sha256":digest(main),
               "replayed_worker_sha256":digest(worker),"card_worker_sha256":digest(install_worker),
               "model_sha256":digest(weights),"restore_sha256":digest(stock),
               "launcher_sha256":digest(loader),"rootfs_sha256":digest(rootfs),
               "verification":"E147 native and ARM instruction replay with modeled device arithmetic"}
    check(digest(stock_main(updater)) == receipt["main_sha256"],"Packaged main differs from the replayed image")
    files = {
        "README.md":readme.encode(),
        "card/DCOLYMP/E1479999.BIN":updater,
        "card/OM3MOD/SR/M5ON.TXT":b"M5-PLAYBACK\n",
        "card/OM3MOD/SR/M5PLAY.BIN":install_worker,
        "card/OM3MOD/SR/M5MODEL.BIN":weights,
        "restore/DCOLYMP/E1479999.BIN":stock,
        "AIMET-LICENSE.md":license_file,
        "evidence/build.json":(json.dumps(receipt,indent=2)+"\n").encode(),
        "evidence/playback.json":replay_path.read_bytes(),
        "evidence/dml-native.json":native_path.read_bytes(),
        **chain_files,
        **extras_files,
    }
    if spatial and not experiment and not adaptive:
        files["evidence/boot-native.json"] = boot_path.read_bytes()
        files["evidence/dml-fallback.json"] = fallback_path.read_bytes()
        files["evidence/watchdog.json"] = watchdog_path.read_bytes()
        files["evidence/cancel-then-crop.json"] = cancel_path.read_bytes()
        files["evidence/spatial-descriptor.json"] = (args.build/"dml-build.json").read_bytes()
        for case in ("untouched","partial"):
            files[f"evidence/dml-{case}.json"] = (args.build/f"playback/dml-{case}.json").read_bytes()
    if release:
        root = HERE.parent
        files = {name:data for name,data in files.items() if not name.startswith("evidence/")}
        files.update({
            "README.md":(HERE/"INSTALL_ENHANCE.md").read_bytes(),
            "LICENSE":(root/"LICENSE").read_bytes(),
            "NOTICE":(root/"NOTICE").read_bytes(),
            "BUILD.json":(json.dumps(receipt,indent=2)+"\n").encode(),
        })
    sums = {name:digest(data) for name,data in files.items()}
    files["SHA256SUMS"] = "".join(f"{sums[name]}  {name}\n" for name in sorted(sums)).encode()
    name = "om3-enhance-1.0" if release else "om3-m5-dml-playback-DEV"
    path = args.out/f"{name}-{receipt['updater_sha256'][:12]}.zip"
    with zipfile.ZipFile(path,"x",zipfile.ZIP_DEFLATED,compresslevel=3) as archive:
        for name,data in files.items():
            archive.writestr(name,data)
    with zipfile.ZipFile(path) as archive:
        check(all(digest(archive.read(name)) == value for name,value in sums.items()),
              "Archive failed read-back verification")
    print(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command",required=True)
    builder = commands.add_parser("build")
    for name in ("main","request","register_map","weights","graph","out"):
        builder.add_argument(name,type=Path)
    builder.add_argument("--extras-main",type=Path)
    builder.add_argument("--spatial",action="store_true",help="Build the experimental 24-row spatial backend")
    builder.add_argument("--chain-body",action="store_true",help="Run all five body layers per 128x32 strip")
    builder.add_argument("--adaptive",action="store_true",help="Diagnose bank interference and select a verified DML layout")
    builder.add_argument("--release",action="store_true",help="Use the camera-qualified layout without diagnostics")
    builder.add_argument("--experiment",action="store_true",help="Run the controlled camera convolution experiment")
    builder.add_argument("--probe-relocated",action="store_true",help="Isolate the remaining differences with weights held at the verified address")
    builder.add_argument("--spatial-disable-pool",action="store_true",help="Clear the candidate max-pool control")
    packer = commands.add_parser("bundle")
    for name in ("stock","build","weights","parent","extractor","out"):
        note = "Development parent ZIP, or AIMET license for a release build" if name == "parent" else None
        packer.add_argument(name,type=Path,help=note)
    packer.add_argument("--extras",type=Path,help="Verified Games + ES sound release archive")
    packer.add_argument("--rebuild-rootfs-tools",type=Path,help="SquashFS tools for a modified launcher")
    args = parser.parse_args()
    (build if args.command == "build" else bundle)(args)
