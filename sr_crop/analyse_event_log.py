"""Print the event timeline from M5EVENT.TXT or a native M5SAVE.BIN snapshot."""

import argparse
from pathlib import Path
import struct

NAMES = {
    1: "image command", 2: "crop adapter", 3: "submit waiter",
    4: "row label", 5: "rows registered", 6: "availability queried",
    7: "availability shifted", 8: "action type", 9: "selection opened",
    10: "wizard step", 11: "GUI message", 12: "paint", 13: "busy closed",
    14: "save crop", 15: "save preparation result",
    16: "save preparation rejected", 17: "confirmed crop dimensions",
    18: "native media preflight",
    20: "bridge entry", 21: "bridge rejected", 22: "output dimensions",
    23: "A53 power requested", 24: "A53 ready", 25: "job numbered",
    26: "progress", 27: "result accepted", 28: "session ended",
    29: "bridge handed back", 30: "stock passthrough",
    40: "buffer group", 41: "buffer pool and bus address", 42: "pool capacity check",
    43: "fixed bank admitted", 44: "buffer check failed", 45: "image buffers overlap",
    46: "native copy failed", 47: "fixed bank capacity",
    48: "save confirmation", 50: "deferred save task", 51: "save operation",
}

POOL_FAILURES = {
    1: "no pool for group",
    2: "invalid address or mismatch with allocator",
    3: "address overflow or mailbox overlap",
    4: "allocation too small",
    5: "fixed bank type or capacity unavailable",
    6: "buffer span does not belong to the active element",
}


def print_record(seq, code, arg, value):
    detail = ""
    if code == 18:
        detail = f"  slot={arg} status={value:#06x}"
    if code == 48:
        detail = "  entering the stock save" if arg == 0 else f"  stock return={value:#010x}"
    if code == 50:
        if arg in (1, 2):
            status = value if value < 1 << 31 else value - (1 << 32)
            detail = f"  {('create' if arg == 1 else 'activate')} returned {status}"
        elif arg == 3:
            detail = f"  task entered with Enhance phase {value}"
        else:
            detail = "  a save task was already active"
    if code == 51:
        detail = "  entering operation 25" if arg == 0 else f"  operation 25 return={value:#010x}"
    if code == 44:
        side = {0: "source", 1: "destination"}.get(arg, "unknown side")
        detail = f"  {side}: {POOL_FAILURES.get(value, 'unknown check')}"
    elif code == 41:
        detail = f"  pool={arg:#06x} bus={value:#010x}"
    elif code == 45:
        detail = f"  source={arg:#010x} destination={value:#010x}"
    elif code == 46:
        detail = f"  status={value:#06x}"
    print(f"{seq:5}  {NAMES.get(code, 'unknown code')} ({code})  arg={arg}  value={value}{detail}")


def analyse_native(data):
    if len(data) != 16 + 128 * 16:
        raise ValueError("Native snapshot has the wrong size")
    magic, count, newest, _ = struct.unpack_from("<4I", data)
    if magic != 0x4d355452 or not count or newest not in (count, count + 1):
        raise ValueError("Native snapshot has an invalid trace header")
    first = max(1, count - 127)
    print(f"M5 native snapshot, sequences {first}–{count}")
    for expected in range(first, count + 1):
        record = struct.unpack_from("<4I", data, 16 + 16 * ((expected - 1) % 128))
        if record[0] != expected:
            raise ValueError(f"Missing or overwritten trace record {expected}")
        print_record(*record)


def analyse(path):
    if path.suffix.lower() == ".bin":
        analyse_native(path.read_bytes())
        return
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or not lines[0].startswith("OM3M5EVENT-1 "):
        raise ValueError("Missing OM3M5EVENT-1 build header; this is not a complete M5 log")
    print(lines[0])
    last = 0
    for number, line in enumerate(lines[1:], 2):
        words = line.split()
        if not words:
            continue
        if words[0] in ("START", "STOP", "WORKER", "PERF", "DML"):
            print(line)
            continue
        if words[0] in ("GAP", "RESET"):
            raise ValueError(f"Trace loss at line {number}: {line}")
        if len(words) != 4 or not all(word.isdecimal() for word in words):
            raise ValueError(f"Malformed event at line {number}: {line}")
        seq, code, arg, value = map(int, words)
        if seq != last + 1:
            raise ValueError(f"Trace sequence jumped at line {number}: {last} to {seq}")
        last = seq
        print_record(seq, code, arg, value)
    if not last:
        print("No MN trace records were copied; inspect START/STOP stages and A53 wake")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    analyse(parser.parse_args().log)


if __name__ == "__main__":
    main()
