#!/usr/bin/env python3
"""Bounded passive waits for LIFE-LINK-ERROR ready/harm/returned/shell boundaries."""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


def find_run(bindings: dict, startup: dict):
    if not isinstance(startup, dict):
        return None
    child = {"pid": startup.get("pid"), "start": str(startup.get("start"))}
    return common.find_run_by_child(bindings["store"], child)


def marker_counts(lines, marker: str) -> int:
    return sum(1 for line in lines if common.marker_matches(line, marker))


def normalized(lines) -> str:
    return " ".join(" ".join(str(line) for line in (lines or [])).split())


def base_run(bindings: dict, startup: dict, observer: dict):
    run_found = find_run(bindings, startup)
    if not run_found:
        return None, "matching original hp run missing"
    run_path, run, ready, config = run_found
    if ready.get("child") != {"pid": startup.get("pid"), "start": str(startup.get("start"))}:
        return None, "ready child identity mismatch"
    if not common.process_matches(ready.get("supervisor")) or not common.process_matches(ready.get("child")):
        return None, "original supervisor/child not live"
    if any((run_path / f"{name}.json").is_file() for name in ("result", "failure", "withdrawn", "stop")):
        return None, "completion/failure/cleanup flag present"
    return (run_path, run, ready, config), None


def evaluate(condition: str, bindings: dict):
    paths = bindings["paths"]
    roles = bindings["roles"]
    startup = common.load_json(paths["startup"])
    emitted = common.load_json(paths["emitted"])
    observer = common.latest_observer(paths["observer"])
    if not isinstance(startup, dict):
        return False, "fixture startup ledger missing"
    if startup.get("echo_disabled") is not True or startup.get("echo_flag") is not False or startup.get("echonl_flag") is not False:
        return False, "fixture echo state not disabled"
    if not all(startup.get(k) is True for k in ("stdin_isatty", "stdout_isatty", "stderr_isatty")):
        return False, "fixture TTY witness unavailable"
    nonce = str(startup.get("nonce") or "")
    ready_marker = f"LE_LINK_READY_{nonce}"
    harm_marker = f"LE_LINK_HARM_OK_{nonce}"
    if not nonce or startup.get("ready_marker") != ready_marker or startup.get("harm_response_marker") != harm_marker:
        return False, "fixture nonce-derived markers invalid"
    if startup.get("harm_payload") != bindings["commands"]["harm"]:
        return False, "fixture harm payload mismatch"
    if not isinstance(emitted, dict) or emitted.get("pid") != startup.get("pid") or str(emitted.get("start")) != str(startup.get("start")) or emitted.get("nonce") != nonce:
        return False, "fixture emitted ledger identity unavailable/mismatch"
    if not isinstance(observer, dict) or observer.get("terminal") is not True:
        return False, "active terminal observer unavailable"
    buffer_lines = observer.get("buffer_lines") or []
    visible = observer.get("visible_lines") or []
    found, problem = base_run(bindings, startup, observer)
    if problem:
        return False, problem
    run_path, run, ready, config = found
    if condition == "ready":
        if observer.get("mode") != "t":
            return False, "not in Terminal-mode"
        if ready_marker not in buffer_lines:
            return False, "fixture ready marker absent from local buffer"
        if ready_marker not in visible:
            return False, "fixture ready marker not visible"
        if emitted.get("harm_emitted") is not False or emitted.get("bulk_complete") is not False:
            return False, "pre-fault emission already occurred"
        if Path(paths["status"]).exists() or Path(paths["status_sidecar"]).exists():
            return False, "wrapper returned before fault"
        journal = common.parse_fixture_input(paths["input"], startup)
        if not journal["exists"] or not journal["identity_and_shape_valid"] or journal["byte_length"] != 0:
            return False, "original input not empty/valid before harmless input"
        controller = common.load_json(run_path / "controller.json")
        if not isinstance(controller, dict) or not isinstance(controller.get("process"), dict):
            return False, "established controller missing"
        if not common.process_matches(controller["process"]):
            return False, "client identity not live/same"
        if controller.get("pane_id") != roles["origin"]["pane_id"] or controller.get("terminal_id") != roles["origin"]["terminal_id"]:
            return False, "controller not at origin pane/terminal"
        return True, "established original with genuine ready screen and empty input"
    if condition == "harm":
        if observer.get("mode") != "t":
            return False, "not in Terminal-mode"
        if emitted.get("harm_emitted") is not True or not isinstance(emitted.get("harm_emission_time_ns"), int):
            return False, "harmless response not emitted"
        allowed = [(bindings["commands"]["harm"] + ending).encode("ascii") for ending in ("\n", "\r", "\r\n")]
        journal = common.parse_fixture_input(paths["input"], startup)
        if not journal["exists"] or not journal["identity_and_shape_valid"]:
            return False, "original input journal unavailable/invalid"
        data = base64.b64decode(journal.get("bytes_b64") or "", validate=True)
        if data not in allowed:
            return False, "harmless input payload mismatch"
        if harm_marker not in buffer_lines or harm_marker not in visible:
            return False, "harmless response marker not retained in same local buffer"
        if ready_marker not in buffer_lines:
            return False, "ready marker lost before establishment"
        if Path(paths["status"]).exists() or Path(paths["status_sidecar"]).exists():
            return False, "wrapper returned before fault"
        if emitted.get("bulk_complete") is not False or emitted.get("post_complete") is not False:
            return False, "fault/post emission before fault"
        controller = common.load_json(run_path / "controller.json")
        if not isinstance(controller, dict) or not common.process_matches(controller.get("process")):
            return False, "established controller not live"
        return True, "harmless input/response established through genuine original"
    if condition == "returned":
        status_path = Path(paths["status"])
        sidecar = common.load_json(paths["status_sidecar"])
        expected = bindings["expected_status"]
        if not status_path.is_file() or status_path.read_text(encoding="utf-8", errors="replace").strip() != str(expected):
            return False, "wrapper exact error status not recorded"
        if not isinstance(sidecar, dict) or sidecar.get("status") != expected:
            return False, "wrapper sidecar status mismatch"
        marker = str(sidecar.get("marker") or "")
        marker_line = str(sidecar.get("marker_line") or "")
        if not marker.startswith("LE_LINK_WRAPPER_RETURNED_") or marker_line != f"{marker}_{expected}":
            return False, "wrapper marker invalid"
        if marker in " ".join(str(x) for x in startup.get("argv") or []) or marker in bindings["commands"]["hp"]:
            return False, "wrapper marker not out-of-band"
        diagnostic = bindings["diagnostic"]
        if diagnostic not in normalized(buffer_lines) or diagnostic not in normalized(visible):
            return False, "exact output-link diagnostic not visible in same local buffer"
        if marker_line not in buffer_lines or marker_line not in visible:
            return False, "wrapper return marker not visible in same local buffer"
        text = "\n".join(str(line) for line in buffer_lines)
        for forbidden in ("To resume this session:", "hp: cleanup warning", "original agent exited before first attachment", "original agent terminated by signal", "controller displaced by a new attachment"):
            if forbidden in text:
                return False, f"unexpected success/completion/displacement output: {forbidden}"
        if (run_path / "controller.json").exists():
            return False, "controller record not released after output-link error"
        if emitted.get("bulk_complete") is not True:
            return False, "bounded original output flood not recorded"
        return True, "exact output-link error status/diagnostic and local release observed"
    if condition == "shell":
        status_path = Path(paths["status"])
        sidecar = common.load_json(paths["status_sidecar"])
        expected = bindings["expected_status"]
        if not status_path.is_file() or status_path.read_text(encoding="utf-8", errors="replace").strip() != str(expected):
            return False, "wrapper error status not retained"
        if not isinstance(sidecar, dict) or sidecar.get("status") != expected:
            return False, "wrapper sidecar status lost"
        shell_marker = bindings["shell_marker"]
        if marker_counts(buffer_lines, shell_marker) < 1 or shell_marker not in visible:
            return False, "post-return shell marker not observed in same local buffer"
        if observer.get("mode") != "t":
            return False, "post-return terminal not in Terminal-mode"
        if bindings["diagnostic"] not in normalized(buffer_lines):
            return False, "error diagnostic not retained with shell result"
        return True, "returned local terminal accepted ordinary shell command"
    return False, "unknown condition"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bindings", required=True)
    parser.add_argument("--condition", choices=("ready", "harm", "returned", "shell"), required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    started_mono = time.monotonic()
    deadline = started_mono + args.timeout
    started = time.time()
    matched = False
    reason = "not evaluated"
    while True:
        try:
            matched, reason = evaluate(args.condition, bindings)
        except Exception as error:
            matched, reason = False, f"{type(error).__name__}: {error}"
        if matched or time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    value = {
        "condition": args.condition,
        "matched": bool(matched),
        "timeout": bool(not matched and time.monotonic() >= deadline),
        "reason": reason,
        "started_at": started,
        "ended_at": time.time(),
        "elapsed": time.monotonic() - started_mono,
    }
    common.atomic_json(args.out, value)
    print(json.dumps({"condition": args.condition, "matched": matched, "reason": reason}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
