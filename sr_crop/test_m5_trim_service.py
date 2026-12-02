"""Run the packaged ARM service against a file-backed model of the mailbox."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
from uuid import uuid4

from qiling import Qiling
from qiling.const import QL_VERBOSE
from qiling.os.posix.syscall.mman import ql_syscall_mmap2

from run_m5_guest import readv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("worker", "weights", "fixture", "report"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--dml-output",type=Path,help="Exercise the DML worker and write its output pool")
    parser.add_argument("--reject-dml", action="store_true", help="Verify refusal of incompatible arithmetic")
    parser.add_argument("--spatial", action="store_true", help="Model a spatial 3x3 DML strip")
    parser.add_argument("--chain", type=Path, help="Chain build's dml-build.json")
    parser.add_argument("--experiment", type=Path, help="Controlled experiment build's dml-build.json")
    parser.add_argument("--experiment-control", type=Path, help="Previously recorded raw 128x24 hardware control")
    parser.add_argument("--experiment-fault", help="Case name to corrupt during replay")
    parser.add_argument("--chain-bias-shift",type=int,default=0)
    parser.add_argument("--chain-slow",action="store_true",help="Inject extra time for chain submissions")
    parser.add_argument("--chain-bad-first",action="store_true",help="Corrupt the standalone trained preflight")
    parser.add_argument("--adaptive-case",choices=("bias","weights","both","all","stage"),
                        help="Inject a failure addressed by a specific adaptive layout")
    parser.add_argument("--dml-mid-failure", action="store_true", help="Fail the first strip of tile two")
    parser.add_argument("--dml-invalid-lane",choices=("negative","saturated"),
                        help="Inject an invalid lane in the first strip of tile two")
    parser.add_argument("--capture-fault", choices=("untouched","partial"), help="Model spatial DMA write failures")
    args = parser.parse_args()
    experiment = args.experiment is not None
    if experiment:
        from dml_chain_replay import execute
        from dml_experiment import analyse
        args.spatial = True
        data = json.loads(args.experiment.read_bytes())
        cases = data["experiments"]
        if not args.experiment_control or not args.dml_output:
            parser.error("--experiment needs a hardware control capture and --dml-output")
        frozen = args.experiment_control.read_bytes()
        assert frozen[:4]==b"M5S1" and len(frozen)==210840
        frozen_output = frozen[-(24*8704+128):-128]
    chain = args.chain is not None
    adaptive = []
    release_layout = None
    if chain:
        args.spatial = True
        from dml_chain_replay import execute
        from dml_chain import WIDTH, ROWS, STRIPS_PER_TILE, QUALIFICATION_REQUESTS
        build=json.loads(args.chain.read_bytes())
        registers = {int(k):v for k,v in build["submitted_registers"].items()}
        adaptive=build.get("adaptive_layouts",[])
        release_layout=build.get("release_layout")
    release = release_layout is not None
    if release and args.adaptive_case not in (None,"all"):
        parser.error("The release replay supports only failure of the fixed layout")
    if args.adaptive_case and not adaptive:
        parser.error("--adaptive-case requires an adaptive chain build")
    if args.dml_invalid_lane and (not adaptive or args.adaptive_case or args.dml_mid_failure):
        parser.error("--dml-invalid-lane requires the default adaptive layout")
    reject_render = args.dml_mid_failure or bool(args.dml_invalid_lane)
    packed_digest=sha256()
    mid_request = QUALIFICATION_REQUESTS+STRIPS_PER_TILE+1 if chain else 36
    if adaptive:
        mid_request=(5 if release else 8)+adaptive[release_layout if release else 0]["requests"]+1
    if (args.reject_dml or args.spatial or args.dml_mid_failure) and not args.dml_output:
        parser.error("DML options require --dml-output")
    if args.dml_mid_failure and (not args.spatial or args.reject_dml):
        parser.error("--dml-mid-failure requires spatial arithmetic")
    if args.capture_fault and (not args.spatial or not args.reject_dml):
        parser.error("--capture-fault requires the spatial fallback test")
    source = (args.fixture/"bridge-input.bin").read_bytes()
    expected = (args.fixture/"bridge-output.bin").read_bytes()
    desc = bytearray((args.fixture/"trim-descriptors.bin").read_bytes())
    desc[:8] = desc[24:32] = bytes(8)
    trace = json.loads((args.fixture/"bridge-trace.json").read_text(encoding="utf-8"))
    expected_pitch = len(expected)//240
    sent = received = ack = 0
    polls_before_claim = 0
    result = bytearray(len(expected))
    base = mapped_file = None
    clock_ns = 100_000_000_000
    dml_control = dml_output = None
    projections = releases = 0
    if args.dml_output:
        import numpy as np
        from dml_matrix import feature_view

    root = args.report.resolve().parent/f"arm-playback-{uuid4().hex}"
    root.mkdir()
    try:
        shutil.copyfile(args.weights, root/"weights")
        (root/"shared").write_bytes(bytes(8192))
        ql = Qiling([str(args.worker.resolve()), "/weights"], rootfs=str(root),
                    env={"M5_EVENT_LOG": "/events", "M5_DML_CAPTURE": "/strip"}, verbose=QL_VERBOSE.OFF)
        ql.add_fs_mapper("/dev/mem", str(root/"shared"))
        if chain:
            # Assign a fixed cost to the compiled A53 reference for branch
            # coverage. Qiling host load must not decide the selected backend.
            from elftools.elf.elffile import ELFFile
            with (args.chain.parent/"config-arm/graph.o").open("rb") as obj, args.worker.open("rb") as binary:
                elf = ELFFile(obj)
                symbol, = elf.get_section_by_name(".symtab").get_symbol_by_name("sr_graph")
                code = elf.get_section(symbol["st_shndx"]).data()
                entry = symbol["st_value"] & ~1
                start = code[entry:entry+32]
                addresses = []
                for segment in ELFFile(binary).iter_segments():
                    if segment["p_type"] == "PT_LOAD" and segment["p_flags"] & 1:
                        data = segment.data()
                        assert data.count(start) <= 1
                        if start in data:
                            addresses.append(segment["p_vaddr"] + data.index(start))
                address, = addresses
            def reference_tick(_guest):
                nonlocal clock_ns
                clock_ns += 100_000_000
            ql.hook_address(reference_tick,address)
        ql.os.set_syscall("readv", readv)
        def mmap2(guest, addr, size, prot, flags, fd, offset):
            nonlocal base, mapped_file, dml_control, dml_output
            if args.dml_output and offset == 0x2a0f98:
                expected_size = (0xa7000 if chain or (experiment and "preload" in cases[0]) else
                                 0xa6000 if experiment else 0xa4000)
                assert dml_control is None and size == expected_size
                dml_control = guest.mem.map_anywhere(size,info="DML control, input and bank")
                signature = (0x4143444c if adaptive else 0x5845444c if experiment else 0x3543444c if chain else
                             0x5333444c if args.spatial else 0x4d35444c)
                guest.mem.write(dml_control,struct.pack("<I",signature))
                return dml_control
            if args.dml_output and offset == 0x2a0a90:
                assert dml_output is None and size == 0x34000
                dml_output = guest.mem.map_anywhere(size,info="DML output")
                return dml_output
            if offset != 0x2a0355:
                return ql_syscall_mmap2(guest, addr, size, prot, flags, fd, offset)
            assert base is None and size == 8192 and prot == 3 and flags == 1
            mapped_file = guest.os.fd[fd]
            base = guest.mem.map_anywhere(size, info="M5 mailbox")
            guest.mem.write(base+60, bytes(desc))
            guest.mem.write(base+44, struct.pack("<4I", len(source)//240, expected_pitch, len(source), len(expected)))
            guest.mem.write(base+4, struct.pack("<I", 101))
            return base

        def service_wait(guest, *_args):
            nonlocal sent, received, ack, polls_before_claim, projections, releases, clock_ns
            assert base is not None
            ready, request, active, cancel, seq, previous, action, offset, count = struct.unpack(
                "<9I", guest.mem.read(base, 36))
            if polls_before_claim < 3:
                assert ready == 0 and active == 0
                polls_before_claim += 1
                if polls_before_claim == 3:
                    guest.mem.write(base+112, b"OM3M5PLAY-V1\xa9\x53\x14\x70")
                return 0
            assert ready == 0x4d355032 and request == 101 and cancel == 0
            if guest.mem.read_ptr(base+108, size=4) == 101:
                assert active == 0
                guest.emu_stop()
                return 0
            if dml_control is not None:
                issued, answered, job = struct.unpack("<3I",guest.mem.read(dml_control+4,12))
                if issued != answered:
                    assert job == request == active == 101
                    if args.spatial:
                        error = 0
                        if guest.mem.read_ptr(dml_control+40,size=4):
                            releases += 1
                        elif experiment:
                            mode=guest.mem.read_ptr(dml_control+48,size=4)
                            assert mode == projections % len(cases)
                            case=cases[mode]
                            regs={int(k):v for k,v in case["regs"].items()}
                            execute(regs,guest.mem,dml_control,dml_output,1,0,
                                    "preflight" if args.experiment_fault==case["name"] else None)
                            if mode==0:
                                # Inject the measured DMA tensor for both controls.
                                guest.mem.write(dml_output+128,frozen_output)
                            projections += 1
                            guest.mem.write(dml_control+44,struct.pack("<I",0x4001))
                        elif chain:
                            projections += 1
                            count = guest.mem.read_ptr(dml_control+48,size=4)
                            fault = args.capture_fault or ("stage" if args.reject_dml else None)
                            if args.chain_bad_first and projections == 2:
                                fault = "preflight"
                            current=registers
                            if adaptive:
                                mode,_,phase=struct.unpack("<3I",guest.mem.read(dml_control+52,12))
                                if release:
                                    assert mode==release_layout and phase in (0,4,5,6,7,8)
                                layout=adaptive[mode]
                                current={int(k):v for k,v in layout["regs"].items()}
                                assert count=={5:2,6:3,7:5,8:5}.get(phase,1)
                                # Verify each separate control actually zeros the
                                # other class of later-stage data in guest memory.
                                if phase in (1,2,3,4):
                                    for stage in range(1,5):
                                        reg=0x400+stage*256
                                        bank=current[reg+0x34]*16-0xa0f98000
                                        bias=current[reg+0x38]*16-0xa0a90000
                                        assert bool(any(guest.mem.read(dml_control+bank,9216))) == (phase in (2,4))
                                        assert bool(any(guest.mem.read(dml_output+bias,32))) == (phase in (3,4))
                                kind=args.adaptive_case
                                bad_weight=kind in ("weights","both") and mode in (0,1) and phase in (2,4)
                                bad_bias=kind in ("bias","both") and mode in (0,2) and phase in (3,4)
                                if bad_weight or bad_bias or (kind=="all" and phase==4):
                                    fault="preflight"
                                if kind=="stage" and mode==0 and phase==6:
                                    fault="stage"
                                if phase==8:
                                    start=current[0x420]*16-0xa0f98000
                                    length=(current[0x46c]>>16)*current[0x428]*16
                                    packed_digest.update(guest.mem.read(dml_control+start,length))
                                    if args.dml_invalid_lane and projections==mid_request:
                                        fault="invalid-"+args.dml_invalid_lane
                            execute(current,guest.mem,dml_control,dml_output,count,args.chain_bias_shift,fault)
                            error = int(args.dml_mid_failure and projections == mid_request)
                            if args.chain_slow:
                                clock_ns += 150_000_000
                            guest.mem.write(dml_control+44,struct.pack("<I",0x4001))
                        else:
                            strip = guest.mem.read(dml_control+0x1000,24*136*64)
                            bank = guest.mem.read(dml_control+0x54000,9*32*16*2)
                            activation = np.frombuffer(strip,"<i2").reshape(24,136,32)[:,:128,:16]
                            taps = np.frombuffer(bank,"<i2").reshape(3,3,32,16)[:,:,:16,:]
                            padded = np.pad(activation,((1,1),(1,1),(0,0)))
                            windows = np.lib.stride_tricks.sliding_window_view(padded,(3,3),axis=(0,1))
                            window_rows = windows.transpose(0,1,3,4,2).reshape(-1,144)
                            kernel = taps.transpose(0,1,3,2).reshape(144,16)
                            # Float64 exactly represents the integer sums for these int16 operands.
                            # Match the right shift measured on the camera. The unpooled
                            # descriptor still needs a physical confirmation.
                            values = np.clip(np.floor(window_rows.astype("f8") @ kernel / 32768),
                                             -32768,32767).astype("<i2")
                            if args.reject_dml:
                                values[0,0] ^= 64
                            out = np.zeros((24,136,32),dtype="<i2")
                            out[:,:128,:16] = values.reshape(24,128,16)
                            assert guest.mem.read(dml_output,128) == bytes([0xa5])*128
                            if args.capture_fault == "partial":
                                guest.mem.write(dml_output+128,out[:6].tobytes())
                            elif args.capture_fault != "untouched":
                                guest.mem.write(dml_output+128,out.tobytes())
                            projections += 1
                            error = int(args.dml_mid_failure and projections == 36)
                            guest.mem.write(dml_control+44,struct.pack("<I",0x6200))
                        guest.mem.write(dml_control+16,struct.pack("<I",error))
                        guest.mem.write(dml_control+8,struct.pack("<I",issued))
                        return 0
                    source_map = guest.mem.read(dml_control+0x1000,0x52800)
                    bank = guest.mem.read(dml_control+0x54000,0x50000)
                    sample = feature_view(source_map,16).transpose(0,2,1,3).reshape(225,512).astype(np.int64)
                    weights = np.frombuffer(bank,"<i2").reshape(10,32,32,16)[0,:,:16].transpose(1,0,2)
                    coeff = weights.reshape(16,512).astype(np.int64)
                    active_cols = np.any(coeff,axis=0)
                    dots = sample[:,active_cols] @ coeff[:,active_cols].T
                    values = np.clip(np.rint(dots/16384),-32768,32767).astype("<i2")
                    if args.reject_dml:
                        values[0,0] = 64
                    output = bytearray(0x33900)
                    feature_view(output,10)[:,0,:,:16] = values.reshape(15,15,16)
                    assert guest.mem.read(dml_output,128) == bytes([0xa5])*128
                    guest.mem.write(dml_output+128,bytes(output))
                    guest.mem.write(dml_control+16,bytes(4))
                    guest.mem.write(dml_control+8,struct.pack("<I",issued))
                    projections += 1
                    return 0
            assert active == 101 and previous == ack and seq == ack+1
            if action == 4 and (reject_render or (args.reject_dml and not args.spatial)):
                assert projections == (mid_request if reject_render else 1) and count == 0 and received == 0
                ack = seq
                guest.mem.write(base+20,struct.pack("<I",ack))
                return 0
            assert [action, offset, count] == trace[ack]
            if action == 1:
                assert 0 < count <= 4064 and offset+count <= len(source)
                guest.mem.write(base+128, source[offset:offset+count])
                sent += count
            elif action == 2:
                assert offset == received and 0 < count <= min(len(expected)-received, 4064)
                result[received:received+count] = guest.mem.read(base+128, count)
                received += count
            else:
                assert action == 3 and count == 0 and received == len(expected)
            ack = seq
            guest.mem.write(base+20, struct.pack("<I", ack))
            return 0

        ql.os.set_syscall("mmap2", mmap2)
        def clock_gettime64(guest, clock_id, timespec):
            nonlocal clock_ns
            assert clock_id == 1
            clock_ns += 1_000 if chain else 1_000_000
            guest.mem.write(timespec, struct.pack("<qq", *divmod(clock_ns, 1_000_000_000)))
            return 0

        ql.os.set_syscall("clock_gettime64", clock_gettime64)
        for name in ("nanosleep", "clock_nanosleep", "clock_nanosleep_time64"):
            ql.os.set_syscall(name, service_wait)
        ql.run(timeout=180_000_000 if args.dml_output else 90_000_000)
        assert base is not None and ql.mem.read_ptr(base+108, size=4) == 101
        assert ql.mem.read_ptr(base+8, size=4) == 0
        if release:
            assert not any((root/name).exists() for name in ("events","strip","strip.part"))
            done,total=struct.unpack("<2I",ql.mem.read(base+36,8))
            assert (done,total) == (1 if reject_render else 4,4)
            selected=-1 if args.adaptive_case=="all" else release_layout
            failure=12 if selected<0 else 9 if args.chain_slow else 0
        else:
            lines = (root/"events").read_text(encoding="utf-8").splitlines()
            line, = [record for record in lines if record.startswith("PERF ")]
            timing = dict(word.split("=", 1) for word in line.split()[1:])
            assert timing["job"] == "101"
            if reject_render or (args.reject_dml and not args.spatial):
                assert timing["committed"] == "0" and timing["tiles"] == ("1/4" if reject_render else "0/4")
            else:
                assert timing["committed"] == "1" and timing["tiles"] == "4/4"
                for key in ("input_us", "render_us", "output_us"):
                    assert int(timing[key]) > 0
                assert int(timing["input_chunks"]) == sum(action == 1 for action, _, _ in trace)
                assert int(timing["output_chunks"]) == sum(action == 2 for action, _, _ in trace)
        if release:
            pass  # Release assertions use the exchange and DML requests, without guest traces.
        elif experiment:
            capture=(root/"strip").read_bytes()
            experiment_result=analyse(capture,data["experiment_expected"])
            assert experiment_result["control_passed"] and experiment_result["control_repeat_passed"]
            assert experiment_result["first_mismatch"]==args.experiment_fault, experiment_result
            args.report.with_suffix(".experiment.txt").write_bytes(capture)
        elif adaptive:
            capture=(root/"strip").read_text()
            assert capture.startswith("M5ADAPT1 ") and capture.endswith("END M5ADAPT1\n")
            header,*trials,_=capture.splitlines()
            selected=int(dict(word.split("=") for word in header.split()[1:])["selected"])
            expected_mode={None:0,"bias":1,"weights":2,"both":3,"all":-1,"stage":1}[args.adaptive_case]
            assert selected==expected_mode
            records=[dict(word.split("=") for word in row.split()) for row in trials]
            assert len(records)==(len(adaptive) if selected<0 else selected+1)
            assert records[0]["clean"]==records[0]["first_expected"]
            for case, name in (("weights","weights_only"),("bias","biases_only")):
                mismatch=records[0][name]!=records[0]["first_expected"]
                assert mismatch == (args.adaptive_case in (case,"both"))
            if selected>=0:
                assert all(records[-1][f"stage{s}"]==records[-1][f"expected{s}"] for s in range(2,6))
            args.report.with_suffix(".adaptive.txt").write_text(capture,encoding="utf-8")
            line,=[record for record in lines if record.startswith("DML ")]
            profile=dict(word.split("=",1) for word in line.split()[1:])
            failure=12 if selected<0 else 9 if args.chain_slow else 0
            assert int(profile["fallback_reason"])==failure
            assert int(profile["tiles"])==(0 if failure else 1 if reject_render else 4)
        elif chain:
            capture = (root/"strip").read_text()
            assert capture.startswith("M5CHAIN3 ") and capture.endswith("END M5CHAIN3\n")
            diagnosis = ("partial or differently laid out output" if args.capture_fault=="partial" else
                         "untouched output" if args.capture_fault else
                         "numerical mismatch" if args.reject_dml or args.chain_bad_first else "signed samples match")
            failure = (7 if args.capture_fault else 8 if args.reject_dml else
                       10 if args.chain_bad_first else 9 if args.chain_slow else 0)
            probe_line = capture.splitlines()[1]
            if args.capture_fault:
                assert "bias_shift=-1" in capture and "fallback=7" in capture
                assert f"written={6*WIDTH*16 if args.capture_fault=='partial' else 0} " in capture
                assert set(probe_line.split()[1:]) == {"-23131"}
            else:
                assert f"written={ROWS*WIDTH*16} " in capture
                assert f"bias_shift={args.chain_bias_shift}\n" in capture
                dots = [line.split()[2:] for line in capture.splitlines() if line.startswith("dot_probe ")]
                assert len(dots)==2
                for words, dot in zip(dots, (64,-64), strict=True):
                    expected_bias = [((8+c%8)*64 if c%8 else 32)*(1 if c<8 else -1) for c in range(16)]
                    assert list(map(int,words)) == [max(0,(bias>>args.chain_bias_shift)+dot)
                                                    for bias in expected_bias]
                hashes = [dict(word.split("=") for word in line.split()) for line in capture.splitlines()
                          if line.startswith("stage=")]
                sample_rows = [line.split()[3:] for line in capture.splitlines() if line.startswith("samples ")]
                assert len(sample_rows) == (15 if args.reject_dml else 3 if args.chain_bad_first else 9)
                assert all(len(row)==16 for row in sample_rows)
                if args.chain_bad_first:
                    assert hashes[0]["expected"] != hashes[0]["observed"]
                    assert hashes[4]["observed"] == "00000000"
                elif args.reject_dml:
                    assert all(h["expected"] == h["observed"] for h in hashes[:2])
                    assert hashes[2]["expected"] != hashes[2]["observed"]
                else:
                    assert all(h["expected"] == h["observed"] for h in hashes[3:])
            args.report.with_suffix(".chain.txt").write_text(capture,encoding="utf-8")
            line, = [record for record in lines if record.startswith("DML ")]
            profile = dict(word.split("=",1) for word in line.split()[1:])
            assert int(profile["fallback_reason"]) == failure, profile
            assert int(profile["submissions"]) == projections
            assert int(profile["tiles"]) == (0 if failure else 1 if args.dml_mid_failure else 4)
        elif args.spatial:
            from analyse_dml_strip import analyse
            capture = (root/"strip").read_bytes()
            capture_report = analyse(capture)
            assert capture_report["irq"] == "0x6200" and capture_report["guards_intact"] == [True,True]
            expected_capture = {"untouched":"untouched output","partial":"partial or differently laid out output"}.get(
                args.capture_fault,"numerical mismatch" if args.reject_dml else "signed samples match")
            assert capture_report["diagnosis"] == expected_capture, capture_report["diagnosis"]
            args.report.with_suffix(".strip.bin").write_bytes(capture)
            line, = [record for record in lines if record.startswith("DML ")]
            profile = dict(word.split("=",1) for word in line.split()[1:])
            assert int(profile["submissions"]) == projections
            assert int(profile["fallback_reason"]) == (1 if args.reject_dml else 0)
            assert int(profile["tiles"]) == (0 if args.reject_dml else 1 if args.dml_mid_failure else 4)
    finally:
        if mapped_file is not None:
            try:
                mapped_file.close()
            except OSError:
                pass
        for file in (root/"weights", root/"shared", root/"events", root/"strip", root/"strip.part"):
            if file.exists():
                file.chmod(0o600)
                file.unlink()
        root.rmdir()

    if reject_render or (args.reject_dml and not args.spatial):
        report = {"worker_sha256":sha256(args.worker.read_bytes()).hexdigest(),
                  "rejected_incompatible_arithmetic":not reject_render,
                  "rejected_mid_render":reject_render,"dml_submissions":projections,
                  "output_bytes":received,"invalid_lane":args.dml_invalid_lane}
        if release:
            report["diagnostic_files_absent"] = True
        args.report.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(report))
        return
    assert sent == sum(count for action, _, count in trace if action == 1)
    assert received == len(expected) and ack == len(trace)
    error = max(abs(a-b) for a, b in zip(result, expected, strict=True))
    assert error <= (3 if args.dml_output else 1), f"ARM differs from the host by {error} byte levels"
    if args.dml_output:
        if release:
            expected_jobs=2 if selected<0 else 5+adaptive[selected]["requests"]*(1 if args.chain_slow else 4)
        elif adaptive:
            setup={None:8,"bias":11,"weights":14,"both":17,"all":14,"stage":13}[args.adaptive_case]
            expected_jobs=setup if selected<0 else setup+adaptive[selected]["requests"]*(1 if args.chain_slow else 4)
        elif chain:
            expected_jobs = (1 if args.capture_fault else 2 if args.chain_bad_first else
                             QUALIFICATION_REQUESTS+3 if args.reject_dml else
                             QUALIFICATION_REQUESTS+STRIPS_PER_TILE*(1 if args.chain_slow else 4))
        else:
            expected_jobs = 0
        assert projections == (len(cases)+1 if experiment else expected_jobs if chain else
                               1 if args.reject_dml else 30*4+5 if args.spatial else 584*4+8)
        assert releases == int(experiment or (adaptive and selected<0) or
                               (args.spatial and (args.reject_dml or args.chain_slow or args.chain_bad_first)))
        args.dml_output.write_bytes(result)
    report = {"worker_sha256": sha256(args.worker.read_bytes()).hexdigest(),
              "reference_sha256": sha256(expected).hexdigest(),
              "weights_sha256": sha256(args.weights.read_bytes()).hexdigest(),
              "bytes": len(result), "max_byte_error": error,
              "worker_polls_before_mailbox_claim": polls_before_claim,
              "profile_reported_all_stages": not release}
    if args.dml_output:
        report.update(dml_submissions=projections,dml_arithmetic="host model with one fixed accumulator shift",
                      output_sha256=sha256(result).hexdigest())
    if experiment:
        report.update(experiment=experiment_result,dml_release_requests=releases,
                      experiment_fault=args.experiment_fault,
                      control_capture_sha256=sha256(frozen).hexdigest())
    elif release:
        report.update(adaptive=True,selected_layout=selected,fallback_reason=failure,
                      dml_release_requests=releases,diagnostic_files_absent=True,
                      packed_input_sha256=packed_digest.hexdigest())
    elif adaptive:
        report.update(adaptive=True,selected_layout=selected,layout_attempts=records,fallback_reason=failure,
                      dml_release_requests=releases,profile=profile,
                      packed_input_sha256=packed_digest.hexdigest(),
                      timing_source="injected test clock; physical performance unmeasured")
    elif chain:
        report.update(spatial=True,chain=True,used_a53_fallback=bool(failure),fallback_reason=failure,
                      dml_release_requests=releases,capture_diagnosis=diagnosis,profile=profile,
                      timing_source="injected test clock; physical performance unmeasured")
    elif args.spatial:
        report.update(spatial=True, used_a53_fallback=args.reject_dml, dml_release_requests=releases,
                      capture_diagnosis=capture_report["diagnosis"])
    args.report.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
