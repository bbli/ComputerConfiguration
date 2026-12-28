#!/usr/bin/env python3
"""Exact-owned cleanup helper for ORIGIN-START-ABORT.

Reads only this capture's recorded support/product identities, verifies exact
PID+kernel-start identities before signalling, and bounded-terminates only
those exact owned processes. Never broad-matches or touches another session.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import time
from pathlib import Path


def proc_record(pid):
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        fields = raw[raw.rfind(") ") + 2 :].split()
        return {"pid": int(pid), "start": fields[19], "state": fields[0]}
    except (OSError, ValueError, IndexError):
        return None


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def add(identities, label, value):
    if not isinstance(value, dict):
        return
    pid = value.get("pid")
    start = value.get("start")
    if (not pid or start is None) and isinstance(value.get("child"), dict):
        pid = value["child"].get("pid")
        start = value["child"].get("start")
    if pid and start is not None:
        identities.setdefault((int(pid), str(start)), set()).add(label)


def collect(capture: Path):
    identities = {}
    proxy = read_json(capture / "proxy-process.json")
    if proxy:
        add(identities, "proxy", proxy)
    fixture = read_json(capture / "fixture.json")
    if fixture:
        add(identities, "original-fixture-a", fixture)
        if isinstance(fixture.get("child"), dict):
            add(identities, "original-fixture-c", fixture["child"])
    fixture_child = read_json(capture / "fixture-child.json")
    if fixture_child:
        add(identities, "original-fixture-c", fixture_child)
    blocked = read_json(capture / "gate" / "ready-blocked.json")
    if blocked:
        add(identities, "supervisor", blocked)
    for path in sorted(capture.glob("observer-*.json")):
        doc = read_json(path)
        if not doc:
            continue
        helper = (doc.get("helper") or {}).get("identity")
        if helper is None:
            helper = ((doc.get("helper") or {}).get("record") or {}).get("process")
        add(identities, "helper", helper)
        for entry in (doc.get("runs") or {}).values():
            add(identities, "supervisor", entry.get("supervisor_identity"))
            add(identities, "original-fixture-a", entry.get("child_identity"))
        fixture_doc = doc.get("fixture") or {}
        add(identities, "original-fixture-a", fixture_doc.get("identity_a"))
        add(identities, "original-fixture-c", fixture_doc.get("identity_c"))
        add(identities, "original-fixture-a", fixture_doc.get("process_a"))
        add(identities, "original-fixture-c", fixture_doc.get("process_c"))
        processes = doc.get("processes") or {}
        for record in processes.get("caller_candidates") or []:
            add(identities, "caller-cli", record)
        for record in processes.get("origin_nvim_candidates") or []:
            add(identities, "origin-nvim", record)
        add(identities, "proxy", doc.get("proxy", {}).get("process"))
    return identities


def terminate_exact(label, pid, start):
    record = proc_record(pid)
    result = {
        "label": label,
        "pid": pid,
        "start": start,
        "initial_record": record,
        "present_initial": bool(record and str(record.get("start")) == str(start)),
        "signals": [],
        "present_final": False,
        "final_record": None,
    }
    if not result["present_initial"]:
        return result

    def exact_live():
        current = proc_record(pid)
        return current if current and str(current.get("start")) == str(start) and current.get("state") != "Z" else None

    current = exact_live()
    if current:
        try:
            os.kill(pid, signal.SIGTERM)
            result["signals"].append({"signal": "SIGTERM", "time_ns": time.time_ns(), "delivered": True})
        except ProcessLookupError:
            result["signals"].append({"signal": "SIGTERM", "time_ns": time.time_ns(), "delivered": False})
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and exact_live():
            time.sleep(0.03)
    current = exact_live()
    if current:
        try:
            os.kill(pid, signal.SIGKILL)
            result["signals"].append({"signal": "SIGKILL", "time_ns": time.time_ns(), "delivered": True})
        except ProcessLookupError:
            result["signals"].append({"signal": "SIGKILL", "time_ns": time.time_ns(), "delivered": False})
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and exact_live():
            time.sleep(0.03)
    final = proc_record(pid)
    result["final_record"] = final
    result["present_final"] = bool(final and str(final.get("start")) == str(start))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    capture = args.capture.resolve()
    identities = collect(capture)
    order = {
        "original-fixture-a": 0,
        "original-fixture-c": 1,
        "supervisor": 2,
        "helper": 3,
        "proxy": 4,
        "caller-cli": 5,
        "origin-nvim": 6,
    }
    results = []
    for (pid, start), labels in sorted(
            identities.items(), key=lambda item: (min(order.get(x, 99) for x in item[1]), item[0][0])):
        label = "+".join(sorted(labels))
        results.append(terminate_exact(label, pid, start))
    output = {"capture": str(capture), "time_ns": time.time_ns(), "identities": results}
    (capture / "cleanup-processes.json").write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"identities": len(results), "output": str(capture / "cleanup-processes.json")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
