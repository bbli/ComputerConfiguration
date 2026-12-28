#!/usr/bin/env python3
"""Exact-owned cleanup helper for CLEAN-STOP-INCOMPLETE.

Reads only identities recorded in this capture's observer/fixture artifacts,
verifies exact PID + kernel start identity before signalling, and bounded
TERM/KILLs only those exact owned processes. Never broad-matches or touches
another session or unrelated process.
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
    fixture = read_json(capture / "fixture.json")
    if fixture:
        add(identities, "original-fixture-a", fixture)
    for pattern in ("observer-*.json", "observer-focus-selection.json"):
        for path in sorted(capture.glob(pattern)):
            doc = read_json(path)
            if not doc:
                continue
            helper = doc.get("helper") or {}
            add(identities, "helper", helper.get("identity"))
            add(identities, "helper", helper.get("process"))
            add(identities, "helper", (helper.get("record") or {}).get("process"))
            for entry in (doc.get("runs") or {}).values():
                add(identities, "supervisor", entry.get("supervisor_identity"))
                add(identities, "supervisor", (entry.get("files") or {}).get("supervisor.json"))
                add(identities, "original-fixture-a", entry.get("child_identity"))
                add(identities, "supervisor", entry.get("supervisor_record"))
                add(identities, "original-fixture-a", entry.get("child_record"))
            for key in ("owned_processes",):
                groups = doc.get(key) or {}
                for role in ("helper", "supervisor", "client", "control"):
                    for record in groups.get(role) or []:
                        add(identities, role, record)
            final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
            if final:
                helper = final.get("helper") or {}
                add(identities, "helper", helper.get("identity"))
                for entry in (final.get("runs") or {}).values():
                    add(identities, "supervisor", entry.get("supervisor_identity"))
                    add(identities, "original-fixture-a", entry.get("child_identity"))
                groups = final.get("owned_processes") or {}
                for role in ("helper", "supervisor", "client", "control"):
                    for record in groups.get(role) or []:
                        add(identities, role, record)
            fault = doc.get("fault") or {}
            activation = fault.get("activation") if isinstance(fault, dict) else None
            if isinstance(activation, dict):
                add(identities, "supervisor", activation)
            fixture_doc = doc.get("fixture") or {}
            add(identities, "original-fixture-a", fixture_doc.get("identity"))
            add(identities, "original-fixture-a", fixture_doc.get("process"))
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
        "supervisor": 1,
        "helper": 2,
        "client": 3,
        "control": 4,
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
