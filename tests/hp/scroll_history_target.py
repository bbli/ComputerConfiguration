#!/usr/bin/env python3
"""Passively choose a visible original late marker from a captured outer viewport."""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--outer-file", type=Path, required=True)
    parser.add_argument("--emitted", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    emitted = json.loads(args.emitted.read_text(encoding="utf-8"))
    late_prefix = str(emitted.get("late_prefix") or "")
    late_final = str(emitted.get("late_final_line") or "")
    if not late_prefix or not late_final:
        raise SystemExit("emitted ledger lacks late marker identity")
    lines = args.outer_file.read_text(encoding="utf-8", errors="replace").splitlines()
    selected = None
    # Prefer the final visible original marker; otherwise any visible late marker.
    for wanted in (late_final, None):
        for index, line in enumerate(lines):
            if wanted is not None:
                position = line.find(wanted)
                if position >= 0:
                    selected = (index, position, wanted)
                    break
            else:
                position = line.find(late_prefix)
                if position >= 0:
                    start = position
                    end = start
                    while end < len(line) and not line[end].isspace():
                        end += 1
                    selected = (index, start, line[start:end])
                    break
        if selected is not None:
            break
    if selected is None:
        raise SystemExit("no visible late original marker in outer capture")
    row_index, column_index, marker = selected
    record = {
        "x": column_index + 1,
        "y": row_index + 1,
        "row": row_index + 1,
        "column": column_index + 1,
        "marker": marker,
        "outer_line": lines[row_index],
        "outer_file": str(args.outer_file),
        "emitted": str(args.emitted),
        "late_prefix": late_prefix,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"x": record["x"], "y": record["y"], "marker": marker}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
