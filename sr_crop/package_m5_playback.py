"""Assemble the E147 playback bridge for local replay. Produces no updater."""

import argparse
from hashlib import sha256
from os import environ
import json
from pathlib import Path
import re
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ENTRY = 0x60F93300
# Both verified parents are FF padding from here up. Each section keeps a
# full 2 KiB slot so the event trace and the reject stubs fit without a
# second relocation, and the load end covers them all.
ENHANCE_ENTRY = 0x60F94000
ENHANCE_END = 0x60F94800
UI_ENTRY = ENHANCE_END
UI_END = 0x60F95000
SUBMIT_ENTRY = UI_END
ADAPTER_ENTRY = 0x60F95800
TRACE_ENTRY = 0x60F96000
ASYNC_ENTRY = 0x60F96200
TRACE_END = 0x60F97000
ENHANCE_ACTION = 0x7F0B
ENHANCE_COMMAND = 22
ENHANCE_LABEL = 0x7F0A
JPEG_EDIT_ROWS = 0x61640C20
JPEG_EDIT_ROWS_PTR = 0x6164173C
JPEG_EDIT_PANEL = 0x6164A628
JPEG_EDIT_PANEL_PTR = 0x6164A92C
STOCK_STRING = 0x610F56A6
IMAGE_COMMAND_SLOT = 0x61998EF8
WIZARD_FACTORY = 0x6129D50B
SELECT_ACTION_TYPE = 0x61260034
OPEN_ACTION = 0x612604AB
BUSY_DESTROY_METHOD = 0x61649018
CROP_CONFIRM_OK_METHOD = 0x61648488
TRIM_SAVE_GUARD_CALL = 0x60C703A4
TRIM_SIZE_CHECK = 0x60D682CE
TRIM_DIAL_SEARCH = 0x60D6C0DC
PAINT_SITE = 0x610F7FE9
GUI_RECEIVE_SITE = 0x610FD05C
STOCK_ENTRY = 0x618F692B
STOCK_END = 0x618F6D48
STOCK_RESIZE_CALL = 0x618F6A9A
STOCK_TRIM_SHA256 = "264acd537db129b8404df959aa1c51319955e0358e28a7e034e4cbb98c7bbf06"
MAIN_BASE = 0x60021020
TOOL = ROOT/"work/toolchain"


def assemble_blob(out, source, stem, address, entry, defs, flags=()):
    out.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).with_name(source)
    obj, elf, blob = (out/f"{stem}.{ext}" for ext in ("o", "elf", "bin"))
    subprocess.run([TOOL/"gas/as-new.exe", "-I", src.parent, *flags, "-o", obj, src], check=True)
    symbols = [arg for pair in defs.items() for arg in ("--defsym", f"{pair[0]}={pair[1]:#x}")]
    subprocess.run([TOOL/"ld/ld-new.exe", "-Ttext", hex(address), "-e", entry,
                    *symbols, "-o", elf, obj], check=True)
    subprocess.run([TOOL/"binutils/objcopy.exe", "-O", "binary", "-j", ".text", elf, blob], check=True)
    return blob


def exported(elf):
    symbols = subprocess.run([TOOL/"binutils/nm-new.exe", elf], check=True,
                             capture_output=True, text=True).stdout
    return {name: int(addr, 16) for addr, name in
            re.findall(r"^([0-9a-f]+) T (m5_enhance_\w+)$", symbols, re.M)}


def assemble(out, enhance=False, dml=None):
    defs = {
        "queue_write_16": 0x60318c80, "stock_resize": 0x618e9a8b, "get_pool": 0x618f73db,
        "pool_info": 0x605426c1, "task_delay": 0x60031581, "copy_bytes": 0x50002909,
        "pool_address": 0x618eb8db, "pool_owner": 0x605421a7, "playback_bus_copy": 0x618ec8af,
        "fopen": 0x608d4d22, "fclose": 0x608d4d2b, "m5_trace": TRACE_ENTRY,
    }
    if enhance:
        defs["post_gui_event"] = 0x61296ccb
    flags = ["--defsym", "enhance_only=1"] if enhance else []
    if dml:
        defs.update({name:dml[name] for name in ("dml_tick","dml_release")})
        flags += ["--defsym", "playback_dml=1"]
    stem = "enhance-bridge" if enhance else "bridge"
    return assemble_blob(out, "m5_trim_bridge.s", stem, ENTRY, "m5_trim_bridge", defs, flags)


def assemble_ui(out, image, percent, dump_trace, chain=None):
    def at(address, size):
        return image[address-MAIN_BASE:address-MAIN_BASE+size]

    defs = {
        "stock_string_continue": STOCK_STRING+6,
        "enhance_worker": ENHANCE_ENTRY,
        "jpeg_select_continue": 0x612c85cd,
        "jpeg_availability_continue": 0x612c8c0d,
        "image_reply": 0x618E2323,
        "draw_rect": 0x610F74E6,
        "wizard_continue": WIZARD_FACTORY+6,
        "enhance_percent": percent,
        "stock_close_busy": 0x612D46C8,
        "enhance_async_active": ASYNC_ENTRY,
        "stock_confirm_ok": 0x612D20E3,
        "stock_trim_save_guard": 0x60C74073,
        "stock_crop_size_equal": 0x60D682D3,
        "stock_crop_size_more": 0x60D682ED,
        "stock_crop_size_reject": 0x60D68373,
        "stock_search_crop_size": 0x60D68B9F,
        "stock_crop_presets": 0x60F009C6,
        "stock_resize_continue": 0x60D6C0EB,
        "trim_save_continue": TRIM_SAVE_GUARD_CALL+5,
        "stock_source_handle": 0x60BCFDDE,
        "stock_edit_handle": 0x60BCF724,
        "enhance_submit": SUBMIT_ENTRY,
        "stock_end_paint": 0x60B1FED8,
        "stock_begin_paint": 0x60B1FE63,
        "paint_continue": PAINT_SITE+7,
        "update_display": 0x610F7B1A,
        "stock_gui_trace": 0x610FD345,
        "gui_continue": GUI_RECEIVE_SITE+5,
        "gui_next": 0x610FD049,
        "enhance_adapter_body": ADAPTER_ENTRY,
        "stock_wait_result": 0x60BB7B35,
        "stock_action_type": 0x6129DA64,
        "open_action_continue": OPEN_ACTION+8,
        "m5_trace": TRACE_ENTRY,
        "dump_trace": dump_trace,
    }
    flags = []
    if chain:
        # The parent has already replaced these three shared entry points.
        # Run our pass first and hand every other case to the existing handler.
        defs.update(stock_string=chain["string"], games_render=chain["paint"],
                    games_gui=chain["gui"])
        flags = ["--defsym", "games_chain=1"]
    ui = assemble_blob(out, "m5_enhance_ui.s", "enhance-ui", UI_ENTRY, "m5_enhance_string",
                       defs, flags)
    exports = exported(ui.with_suffix(".elf"))
    data = bytearray(ui.read_bytes())
    data.extend(bytes(-len(data) % 4))

    def append(part):
        address = UI_ENTRY+len(data)
        data.extend(part)
        return address

    rows = at(JPEG_EDIT_ROWS, 80)
    if (len(rows) != 80 or not rows.endswith(bytes(8)) or
            struct.unpack_from("<4H", rows, 16) != (62, 0, 3204, 0)):
        raise ValueError("Unexpected JPEG Edit action list")
    menu_row = struct.pack("<4H", ENHANCE_ACTION, 0, ENHANCE_LABEL, 0)
    rows_address = append(rows[:24]+menu_row+rows[24:])

    panel = bytearray(at(JPEG_EDIT_PANEL, 16))
    if tuple(struct.unpack("<4I", panel)) != (560, 0xFF0000, 9, 0x6164A35C):
        raise ValueError("Unexpected JPEG Edit panel descriptor")
    descriptors = at(0x6164A35C, 9*12)
    if struct.unpack_from("<6H", descriptors, 24) != (512, 562, 0, 0, 0, 0):
        raise ValueError("Unexpected stock crop panel row")
    panel_row = struct.pack("<6H", 512, ENHANCE_LABEL, 0, 0, 0, 0)
    panel_rows = append(descriptors[:36]+panel_row+descriptors[36:])
    struct.pack_into("<2I", panel, 8, 10, panel_rows)
    panel_address = append(panel)
    if UI_ENTRY+len(data) > UI_END:
        raise ValueError("Enhance UI exceeds its reserved space")
    ui.write_bytes(data)

    def replace(address, expected, new):
        if at(address, len(expected)) != expected or len(expected) != len(new):
            raise ValueError(f"Unexpected bytes at {address:#x}")
        return {"address": address, "expected": expected.hex(), "bytes": new.hex()}

    def pointer(address, expected, new):
        return replace(address, struct.pack("<I", expected), struct.pack("<I", new))

    def site(address, stock):
        """The parent's bytes at an entry point. A combined parent has already
        replaced the stock instruction with a jump, which we chain in front of."""
        raw = at(address, len(stock)//2)
        if chain:
            if raw[0] != 0xDC:
                raise ValueError(f"{address:#x} is not a combined-parent jump")
        elif raw != bytes.fromhex(stock):
            raise ValueError(f"Unexpected bytes at {address:#x}")
        return raw

    string_jump = b"\xdc"+struct.pack("<i", exports["m5_enhance_string"]-STOCK_STRING)+b"\xcb"
    wizard_jump = b"\xdc"+struct.pack("<i", exports["m5_enhance_wizard"]-WIZARD_FACTORY)+b"\xcb"
    paint_jump = b"\xdc"+struct.pack("<i", exports["m5_enhance_paint"]-PAINT_SITE)+b"\xcb\xcb"
    gui_jump = b"\xdc"+struct.pack("<i", exports["m5_enhance_gui_progress"]-GUI_RECEIVE_SITE)
    type_call = b"\xdd"+struct.pack("<i", exports["m5_enhance_lookup_action"]-SELECT_ACTION_TYPE)+b"\x00\x04"
    open_jump = b"\xdc"+struct.pack("<i", exports["m5_enhance_open_action"]-OPEN_ACTION)+b"\xcb"*3
    patches = [
        replace(0x612c85c8, bytes.fromhex("fa44540600"),
                b"\xdc"+struct.pack("<i", exports["m5_enhance_group_select"]-0x612c85c8)),
        replace(0x612c8c05, bytes.fromhex("fac3ae00fad25806"),
                b"\xdc"+struct.pack("<i", exports["m5_enhance_group_availability"]-0x612c8c05)+b"\xcb"*3),
        replace(0x612c8c16, bytes.fromhex("aa08"), bytes.fromhex("aa09")),
        pointer(JPEG_EDIT_ROWS_PTR, JPEG_EDIT_ROWS, rows_address),
        pointer(JPEG_EDIT_PANEL_PTR, JPEG_EDIT_PANEL, panel_address),
        replace(STOCK_STRING, site(STOCK_STRING, "82cd16000000"), string_jump),
        replace(WIZARD_FACTORY, bytes.fromhex("cfe0f8fef81c"), wizard_jump),
        replace(SELECT_ACTION_TYPE, bytes.fromhex("dd30da03000004"), type_call),
        replace(OPEN_ACTION, bytes.fromhex("f1dcf004f005f0f1"), open_jump),
        pointer(BUSY_DESTROY_METHOD, 0x612D46C8, exports["m5_enhance_close_busy"]),
        pointer(CROP_CONFIRM_OK_METHOD, 0x612D20E3, exports["m5_enhance_confirm_no"]),
        replace(TRIM_SAVE_GUARD_CALL, bytes.fromhex("cdcf3ca018"),
                b"\xdc"+struct.pack("<i", exports["m5_enhance_prepare_save"]-TRIM_SAVE_GUARD_CALL)),
        replace(TRIM_SIZE_CHECK, bytes.fromhex("f062a2c91c"),
                b"\xdc"+struct.pack("<i", exports["m5_enhance_crop_size"]-TRIM_SIZE_CHECK)),
        replace(TRIM_DIAL_SEARCH, bytes.fromhex("cdc3caf024"),
                b"\xdc"+struct.pack("<i", exports["m5_enhance_resize"]-TRIM_DIAL_SEARCH)),
        replace(PAINT_SITE, site(PAINT_SITE, "ddef7ea2ff0004"), paint_jump),
        replace(GUI_RECEIVE_SITE, site(GUI_RECEIVE_SITE, "cde9020004"), gui_jump),
        replace(IMAGE_COMMAND_SLOT, struct.pack("<2I", 0, 0x618E2326),
                struct.pack("<2I", ENHANCE_COMMAND, exports["m5_enhance_command"])),
    ]
    return {"ui": ui.name, "uiAddress": UI_ENTRY, "patches": patches,
            "rowsAddress": rows_address, "panelAddress": panel_address,
            "menuStateAddress": exports["m5_enhance_group_availability"],
            "guiAddress": exports["m5_enhance_gui_progress"], "imageCommand": ENHANCE_COMMAND,
            "enhanceAction": ENHANCE_ACTION,
            "drawBarAddress": exports["m5_enhance_draw_bar"], "enhancePhaseAddress": exports["m5_enhance_phase"],
            "enhanceJobAddress": exports["m5_enhance_job"],
            "closeBusyAddress": exports["m5_enhance_close_busy"],
            "cropEditAddress": exports["m5_enhance_check_edit"],
            "finishSubmitAddress": exports["m5_enhance_finish_submit"]}


def relocate(stock, image, start, end, origin, checksum, call_count, replacements):
    original = image[start-MAIN_BASE:end-MAIN_BASE]
    if sha256(original).hexdigest() != checksum:
        raise ValueError(f"Unexpected E147 1.1 function at {start:#x}")
    decoded = subprocess.run([TOOL/"binutils/objdump.exe", "-D", "-b", "binary", "-m", "mn10300",
                              f"--adjust-vma={MAIN_BASE:#x}", f"--start-address={start:#x}",
                              f"--stop-address={end:#x}", stock],
                             check=True, capture_output=True, text=True).stdout
    worker = bytearray(original)
    calls = 0
    trampolines = []
    for match in re.finditer(r"^([0-9a-f]+):\s+(?:[0-9a-f]{2} )+\s+call\s+0x([0-9a-f]+),", decoded, re.M):
        address, target = (int(value, 16) for value in match.groups())
        offset = address-start
        calls += 1
        if start <= target < end:
            raise ValueError(f"Unexpected internal call at {address:#x}")
        target = replacements.get(address, target)
        # Both forms keep the same frame size and callee-saved registers.
        if worker[offset] == 0xdd:
            struct.pack_into("<i", worker, offset+1, target-(origin+offset))
        elif worker[offset] == 0xcd:
            # The short call cannot reach the original text from this section.
            # A long tail jump preserves the saved registers and return address.
            trampoline = origin+len(worker)
            worker.extend(b"\xdc"+struct.pack("<i", target-trampoline))
            displacement = trampoline-(origin+offset)
            struct.pack_into("<h", worker, offset+1, displacement)
            trampolines.append([trampoline, target])
        else:
            raise ValueError(f"Unknown call encoding at {address:#x}")
    if calls != call_count:
        raise ValueError(f"Expected {call_count} native calls at {start:#x}, saw {calls}")
    return worker, trampolines


def assemble_submit(out, stock, image, finish_submit):
    stock_submit = 0x60431825
    submit, submit_trampolines = relocate(stock, image, stock_submit, 0x60431B06, SUBMIT_ENTRY,
        "bc6bb6a4861c8f52aabddf486e0efdde8f0e48bbb899ca0c4fee0e2c38a71b54", 16, {})
    offset = 0x604319EC-stock_submit
    if submit[offset:offset+2] != b"\x80\x07":
        raise ValueError("Unexpected original image command")
    submit[offset+1] = ENHANCE_COMMAND
    stock_adapter = 0x60BD1BFD
    adapter, adapter_trampolines = relocate(stock, image, stock_adapter, 0x60BD1DE9, ADAPTER_ENTRY,
        "06534f8175e3d4fd70b09c6ac6e76a5dca4210a99e9942f27914b101234e4a13", 18,
        {0x60BD1CD4: SUBMIT_ENTRY})
    # Stock event 443 waits for the transport token, then the stock adapter
    # discards its result. Call the same waiter and return its completion.
    offset = 0x60BD1CDB-stock_adapter
    if adapter[offset:offset+5] != bytes.fromhex("82fccc7964"):
        raise ValueError("Unexpected original Trim result site")
    adapter[offset:offset+5] = b"\xdc"+struct.pack("<i", finish_submit-(ADAPTER_ENTRY+offset))
    if SUBMIT_ENTRY+len(submit) > ADAPTER_ENTRY or len(adapter) > 0x800:
        raise ValueError("Enhance image request code exceeds reserved space")
    (out/"enhance-submit.bin").write_bytes(submit)
    (out/"enhance-adapter.bin").write_bytes(adapter)
    return {"submit": "enhance-submit.bin", "submitAddress": SUBMIT_ENTRY,
            "adapter": "enhance-adapter.bin", "adapterAddress": ADAPTER_ENTRY,
            "submitTrampolines": submit_trampolines+adapter_trampolines}


def chain_targets(image):
    """Read the handlers a combined parent installed at the shared sites."""
    def target(site):
        raw = image[site-MAIN_BASE:site-MAIN_BASE+5]
        if len(raw) != 5 or raw[0] != 0xDC:
            return None
        return (site+struct.unpack_from("<i", raw, 1)[0]) & 0xFFFFFFFF

    found = {name: target(site) for name, site in
             (("string", STOCK_STRING), ("paint", PAINT_SITE), ("gui", GUI_RECEIVE_SITE))}
    if any(value is None for value in found.values()):
        return None
    return found


def assemble_enhance(out, stock, parent=None, dml=None, release=False):
    """Build the independent Enhance worker entry for E147 replay."""
    image = (parent or stock).read_bytes()
    worker, trampolines = relocate(stock, image, STOCK_ENTRY, STOCK_END, ENHANCE_ENTRY,
                                   STOCK_TRIM_SHA256, 35, {STOCK_RESIZE_CALL: ENTRY})
    # Send rotated geometry through the same admission checks as landscape.
    # The stock portrait branch allocates a rotation buffer and skips M5.
    rotate = 0x618F6A40-STOCK_ENTRY
    if worker[rotate:rotate+2] != b"\xc0\x76":
        raise ValueError("Unexpected rotation branch")
    worker[rotate:rotate+2] = b"\xca\x02"
    if ENHANCE_ENTRY+len(worker) > ENHANCE_END:
        raise ValueError("Enhance worker exceeds its reserved space")
    trace = assemble_blob(out, "m5_trace.s", "trace", TRACE_ENTRY, "m5_trace",
                          {"trace_fopen": 0x608D4D22, "trace_fwrite": 0x608D4DA9,
                           "trace_fclose": 0x608D4D2B},
                          ["--defsym", "trace_noop=1"] if release or environ.get("TRACE_NOOP") else [])
    bridge = assemble(out, enhance=True, dml=dml)
    if ENTRY+bridge.stat().st_size > ENHANCE_ENTRY:
        raise ValueError("Enhance bridge overlaps the worker")
    worker_file = out/"enhance-worker.bin"
    worker_file.write_bytes(worker)
    exports = exported(bridge.with_suffix(".elf"))
    chain = chain_targets(image)
    dump_trace = exported(trace.with_suffix(".elf"))["m5_enhance_dump_trace"]
    ui = assemble_ui(out, image, exports["m5_enhance_percent"], dump_trace, chain)
    media_check = 0x60D6A2FB
    operation_start = 0x60D6A372
    operation_call = 0x60D6A383
    busy_save = 0x612D4733
    async_blob = assemble_blob(out, "m5_enhance_async.s", "async-save", ASYNC_ENTRY,
        "m5_enhance_async_entry", {"enhance_phase": ui["enhancePhaseAddress"],
        "stock_save_space": 0x60431B06, "enhance_job": ui["enhanceJobAddress"],
        "post_gui_event": 0x61296CCB,
        "stock_operation_continue": operation_start+6, "stock_operation_failed": 0x60D6A38E,
        "stock_save_end": 0x60D6A3F0, "m5_trace": TRACE_ENTRY, "dump_trace": dump_trace,
        "stock_operation": 0x60C6E6E2, "stock_trim_save": 0x612D489B,
        "busy_after_save": busy_save+5, "create_task": 0x6003078F,
        "activate_task": 0x60030899})
    async_exports = exported(async_blob.with_suffix(".elf"))
    if async_exports["m5_enhance_async_active"] != ASYNC_ENTRY or ASYNC_ENTRY + async_blob.stat().st_size > TRACE_END:
        raise ValueError("Unexpected Enhance async task layout")
    jump = b"\xdc"+struct.pack("<i", async_exports["m5_enhance_start_async"] - operation_start)+b"\xcb"
    media_call = b"\xdd"+struct.pack("<i", async_exports["m5_enhance_media_check"] - media_check)+b"\xf0\x2c"
    confirm_jump = b"\xdc"+struct.pack("<i", async_exports["m5_enhance_confirm_trace"] - busy_save)
    operation_trace_call = (
        b"\xdd"+struct.pack("<i", async_exports["m5_enhance_operation_trace"] - operation_call)+b"\xf0\x34")
    ui["patches"].extend([
        {"address": operation_start, "expected": "fca078bb3660", "bytes": jump.hex()},
        {"address": media_check, "expected": "dd0b786cfff02c", "bytes": media_call.hex()},
        {"address": busy_save, "expected": "cd68010004", "bytes": confirm_jump.hex()},
        {"address": operation_call, "expected": "dd5f43f0fff034", "bytes": operation_trace_call.hex()},
    ])
    result = out/"enhance.json"
    result.write_text(json.dumps({"worker": worker_file.name, "workerAddress": ENHANCE_ENTRY,
                                 "bridge": bridge.name, "bridgeAddress": ENTRY,
                                 "parent": (parent or stock).name,
                                 "chain": chain, "trace": trace.name, "traceAddress": TRACE_ENTRY,
                                 "asyncSave": async_blob.name, "asyncSaveAddress": ASYNC_ENTRY,
                                 "asyncEntryAddress": async_exports["m5_enhance_async_entry"],
                                 "asyncQueueAddress": async_exports["m5_enhance_queue"],
                                 "percentAddress": exports["m5_enhance_percent"],
                                 "postProgressAddress": exports["m5_enhance_post_progress"],
                                 "claimAddress": exports["m5_enhance_claim_mailbox"],
                                 "trampolines": trampolines, **ui,
                                 **assemble_submit(out, stock, image, ui["finishSubmitAddress"])},
                                indent=2)+"\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--assemble-only", action="store_true", required=True)
    parser.add_argument("--enhance-stock", type=Path, help="E147 1.1 decoded main block for Enhance replay")
    parser.add_argument("--parent", type=Path,
                        help="main block to integrate into (default: the E147 1.1 stock block)")
    args = parser.parse_args()
    print(assemble_enhance(args.work, args.enhance_stock, args.parent)
          if args.enhance_stock else assemble(args.work))


if __name__ == "__main__":
    main()
