"""Compare the stock and patched isolation traces.

The replay writes isolation-stock.json (image untouched) and
isolation-patched.json (enhance.json applied). Both runs share the same
scripted input and the same observation points, so anything that differs
outside the inserted row is a patch side effect.

Run the two traces first (see M5_PLAYBACK_HANDOFF.md), then:

    python sr_crop/compare_isolation.py <work dir>

Exit code 0 when every assertion holds; 1 otherwise.
"""

import json
import sys
from pathlib import Path

ENHANCE_LABEL = "Enhance 2×"


def load(directory, image):
    path = Path(directory) / f"isolation-{image}.json"
    if not path.exists():
        raise SystemExit(f"missing {path}; run the replay in isolation mode twice")
    return json.loads(path.read_text(encoding="utf-8"))


def rows_of(trace):
    """Text rows with the colour the paint pass gave them, in draw order."""
    out = []
    for entry in trace["drawLog"]:
        if entry.get("op") == "text":
            out.append((entry["text"], entry["colour"], -entry["origin"][1]))
    return out


def passes(rows):
    """Split the rows at each 'JPEG Edit' header; a group can be painted twice."""
    out, current = [], []
    for row in rows:
        if row[0] == "JPEG Edit" and current:
            out.append(current)
            current = []
        current.append(row)
    if current:
        out.append(current)
    return out


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    stock = load(sys.argv[1], "stock")
    patched = load(sys.argv[1], "patched")

    results = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    check("substitutions identical", stock["substitutions"] == patched["substitutions"],
          f'{stock["substitutions"]} vs {patched["substitutions"]}')
    check("state sequence identical", stock["states"] == patched["states"],
          f'{stock["states"]} vs {patched["states"]}')
    check("panel geometry identical", stock["rects"] == patched["rects"])

    stock_rows = rows_of(stock)
    patched_rows = rows_of(patched)
    ours = [row for row in patched_rows if row[0] == ENHANCE_LABEL]
    check("enhance row drawn once per pass", len(ours) == 2, f"{len(ours)} occurrences")

    rest = [row for row in patched_rows if row[0] != ENHANCE_LABEL]
    # Each paint pass starts at the "JPEG Edit" header. The inserted row pushes
    # the last visible row out of the window, so within a pass the patched list
    # is the stock list truncated to the same length; positions move by one row,
    # so the order of labels is what must hold.
    ok, detail, scrolled = True, [], set()
    for index, (stock_pass, patched_pass) in enumerate(
            zip(passes(stock_rows), passes(patched_rows))):
        rest_pass = [row for row in patched_pass if row[0] != ENHANCE_LABEL]
        stock_labels = [text for text, _, _ in stock_pass]
        rest_labels = [text for text, _, _ in rest_pass]
        scrolled.update(stock_labels[len(rest_labels):])
        # The window keeps its row count; our row takes one of the slots, so the
        # remaining stock labels are a prefix of the stock pass.
        if len(patched_pass) != len(stock_pass) or rest_labels != stock_labels[:len(rest_labels)]:
            ok = False
            detail.append(f"pass {index}: {rest_labels} vs {stock_labels}")
    check("stock rows keep text and order within each pass", ok,
          "\n    ".join(detail))
    if scrolled:
        print(f"note: pushed out of the visible window: {sorted(scrolled)}")

    stock_colours = {text: colour for text, colour, _ in stock_rows}
    patched_colours = {text: colour for text, colour, _ in rest}
    changed = {text: (stock_colours[text], patched_colours[text])
               for text in stock_colours.keys() & patched_colours.keys()
               if stock_colours[text] != patched_colours[text]}
    check("stock row colours unchanged", not changed, f"{changed}")

    check("no extra submissions", stock["submissions"] == patched["submissions"],
          f'{len(stock["submissions"])} vs {len(patched["submissions"])}')
    check("card contents unchanged", stock["cardImages"] == patched["cardImages"]
          and stock["originalSha256"] == patched["originalSha256"])
    check("draw log only gains the new row",
          set(t for t, _, _ in patched_rows) - set(t for t, _, _ in stock_rows)
          == {ENHANCE_LABEL},
          "patched adds more than the Enhance label")

    print(f"stock   {len(stock['drawLog'])} paint ops, {len(stock_rows)} rows")
    print(f"patched {len(patched['drawLog'])} paint ops, {len(patched_rows)} rows")
    width = max(len(name) for name, _, _ in results)
    for name, ok, detail in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name.ljust(width)}"
              + ("" if ok else f"  {detail}"))

    # Not an assertion: the row's own attribute. Stock gives its Crop row 22 and
    # its Aspect row 13; the Enhance row currently carries 13, so whether the
    # renderer reads it as disabled still has to be established.
    crop = stock_colours.get("Aspect")
    ours_colour = ours[0][1] if ours else None
    print(f"\ncolour note: Aspect={crop} Enhance={ours_colour}")
    if ours and ours_colour == crop:
        print("  WARN the Enhance row carries the greyed colour of the Aspect row;"
              "\n       decode the row attribute before treating the row as selectable")

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
