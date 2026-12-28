#!/usr/bin/env python3
"""Exact-owned cleanup helper for CLEAN-UNSAFE-ISOLATE.

Reads only identities recorded in this capture's observer/fixture/proxy
artifacts, verifies exact PID + kernel start identity before signalling, and
bounded TERM/KILLs only those exact owned processes. Never broad-matches or
touches another session or unrelated process.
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
    driver_ids = read_json(capture / "driver-identities.json")
    if driver_ids:
        add(identities, "helper", driver_ids.get("helper"))
        for files in (driver_ids.get("runs") or {}).values():
            if not isinstance(files, dict):
                continue
            for name, doc in files.items():
                if not isinstance(doc, dict):
                    continue
                add(identities, "supervisor", doc.get("supervisor"))
                add(identities, "original-fixture", doc.get("child"))
                add(identities, "client", doc.get("process"))
    for path in sorted(capture.glob("fixture*.json")):
        fixture = read_json(path)
        if fixture:
            add(identities, "original-fixture", fixture)
            add(identities, "original-fixture", fixture.get("child"))
    for path in sorted(capture.glob("observer-*.json")):
        if path.name.startswith("observer-events"):
            continue
        doc = read_json(path)
        if not doc:
            continue
        helper = doc.get("helper") or {}
        add(identities, "helper", helper.get("identity"))
        add(identities, "helper", helper.get("process"))
        add(identities, "helper", (helper.get("record") or {}).get("process"))
        for entry in (doc.get("runs") or {}).values():
            if not isinstance(entry, dict):
                continue
            add(identities, "supervisor", entry.get("supervisor_identity"))
            add(identities, "supervisor", entry.get("supervisor_record"))
            add(identities, "supervisor", (entry.get("files") or {}).get("supervisor.json"))
            add(identities, "original-fixture", entry.get("child_identity"))
            add(identities, "original-fixture", entry.get("child_record"))
            add(identities, "client", entry.get("controller_identity"))
            add(identities, "client", entry.get("controller_record"))
            for member in entry.get("group_members") or []:
                add(identities, "original-fixture", member)
            for member in entry.get("group_members_current") or []:
                add(identities, "original-fixture", member)
        groups = doc.get("owned_processes") or {}
        for role in ("helper", "supervisor", "client", "control"):
            for record in groups.get(role) or []:
                add(identities, role, record)
        for fixture in (doc.get("fixtures") or {}).values():
            if isinstance(fixture, dict):
                add(identities, "original-fixture", fixture.get("identity"))
                add(identities, "original-fixture", fixture.get("record"))
                add(identities, "original-fixture", fixture.get("process"))
        final = doc.get("final") if isinstance(doc.get("final"), dict) else {}
        if final:
            helper = final.get("helper") or {}
            add(identities, "helper", helper.get("identity"))
            add(identities, "helper", helper.get("record"))
            for entry in (final.get("runs") or {}).values():
                if not isinstance(entry, dict):
                    continue
                add(identities, "supervisor", entry.get("supervisor_identity"))
                add(identities, "supervisor", entry.get("supervisor_record"))
                add(identities, "original-fixture", entry.get("child_identity"))
                add(identities, "original-fixture", entry.get("child_record"))
                for member in entry.get("group_members") or []:
                    add(identities, "original-fixture", member)
            groups = final.get("owned_processes") or {}
            for role in ("helper", "supervisor", "client", "control"):
                for record in groups.get(role) or []:
                    add(identities, role, record)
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
        "original-fixture": 0,
        "supervisor": 1,
        "helper": 2,
        "proxy": 3,
        "client": 4,
        "control": 5,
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
