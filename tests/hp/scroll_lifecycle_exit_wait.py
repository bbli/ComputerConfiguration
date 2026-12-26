#!/usr/bin/env python3
"""Bounded passive waits for LIFE-EXIT establishment and completed local delivery."""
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


def evaluate(condition: str, bindings: dict):
    paths = bindings["paths"]
    roles = bindings["roles"]
    startup = common.load_json(paths["startup"])
    emitted = common.load_json(paths["emitted"])
    observer = common.latest_observer(paths["observer"])
    if not isinstance(startup, dict):
        return False, "fixture startup ledger missing"
    if startup.get("exit_code") != bindings["exit_code"] or startup.get("trigger") != bindings["trigger"]:
        return False, "fixture declaration mismatch"
    if startup.get("echo_disabled") is not True or startup.get("echo_flag") is not False or startup.get("echonl_flag") is not False:
        return False, "fixture echo state not disabled"
    if not all(startup.get(k) is True for k in ("stdin_isatty", "stdout_isatty", "stderr_isatty")):
        return False, "fixture TTY witness unavailable"
    nonce = str(startup.get("nonce") or "")
    final_marker = str(startup.get("final_marker") or "")
    hint_line = str(startup.get("hint_line") or "")
    ready_marker = f"LE_EXIT_READY_{nonce}"
    if not nonce or final_marker != f"LE_EXIT_FINAL_{nonce}" or hint_line != f"To resume this session: pi --session {nonce}":
        return False, "fixture nonce-derived markers invalid"
    if not isinstance(emitted, dict) or emitted.get("pid") != startup.get("pid") or str(emitted.get("start")) != str(startup.get("start")) or emitted.get("nonce") != nonce:
        return False, "fixture emitted ledger identity unavailable/mismatch"
    if not isinstance(observer, dict) or observer.get("terminal") is not True:
        return False, "active terminal observer unavailable"
    if condition == "established":
        if emitted.get("emitted") is not False:
            return False, "final output already emitted before trigger"
        if observer.get("mode") != "t":
            return False, "not in Terminal-mode"
        buffer_lines = observer.get("buffer_lines") or []
        visible = observer.get("visible_lines") or []
        if ready_marker not in buffer_lines:
            return False, "fixture ready marker absent from local buffer"
        if ready_marker not in visible:
            return False, "fixture ready marker not visible at baseline"
        if final_marker in buffer_lines or hint_line in buffer_lines:
            return False, "final output present before trigger"
        if Path(paths["status"]).exists() or Path(paths["status_sidecar"]).exists():
            return False, "wrapper returned before trigger"
        journal = common.parse_fixture_input(paths["input"], startup)
        if not journal["exists"] or not journal["identity_and_shape_valid"] or journal["byte_length"] != 0:
            return False, "original input not empty/valid before trigger"
        run_found = find_run(bindings, startup)
        if not run_found:
            return False, "matching original hp run missing"
        run_path, run, ready, config = run_found
        if ready.get("child") != {"pid": startup.get("pid"), "start": str(startup.get("start"))}:
            return False, "ready child identity mismatch"
        if not common.process_matches(ready.get("supervisor")) or not common.process_matches(ready.get("child")):
            return False, "original supervisor/child not live"
        controller = common.load_json(run_path / "controller.json")
        if not isinstance(controller, dict) or not isinstance(controller.get("process"), dict):
            return False, "established controller missing"
        if not common.process_matches(controller["process"]):
            return False, "client identity not live/same"
        if controller.get("pane_id") != roles["origin"]["pane_id"] or controller.get("terminal_id") != roles["origin"]["terminal_id"]:
            return False, "controller not at origin pane/terminal"
        if any((run_path / f"{name}.json").is_file() for name in ("result", "failure", "withdrawn", "stop")):
            return False, "completion/failure/cleanup flag before trigger"
        return True, "established original client/agent with genuine ready screen and empty input"
    if condition == "finished":
        if emitted.get("emitted") is not True:
            return False, "fixture final output not emitted"
        if emitted.get("exit_code") != bindings["exit_code"]:
            return False, "fixture exit declaration mismatch"
        if not isinstance(emitted.get("trigger_received_time_ns"), int) or not isinstance(emitted.get("final_emission_time_ns"), int):
            return False, "fixture emission clocks unavailable"
        if emitted["final_emission_time_ns"] < emitted["trigger_received_time_ns"]:
            return False, "fixture emission clock before receipt"
        allowed = [(bindings["trigger"] + ending).encode("ascii") for ending in ("\n", "\r", "\r\n")]
        journal = common.parse_fixture_input(paths["input"], startup)
        if not journal["exists"] or not journal["identity_and_shape_valid"]:
            return False, "original input journal unavailable/invalid"
        data = base64.b64decode(journal.get("bytes_b64") or "", validate=True)
        if data not in allowed:
            return False, "trigger receipt payload mismatch"
        status_path = Path(paths["status"])
        sidecar = common.load_json(paths["status_sidecar"])
        if not status_path.is_file() or status_path.read_text(encoding="utf-8", errors="replace").strip() != str(bindings["exit_code"]):
            return False, "wrapper exact hp status not recorded"
        if not isinstance(sidecar, dict) or sidecar.get("status") != bindings["exit_code"]:
            return False, "wrapper sidecar status mismatch"
        marker = str(sidecar.get("marker") or "")
        marker_line = str(sidecar.get("marker_line") or "")
        if not marker.startswith("LE_EXIT_WRAPPER_RETURNED_") or marker_line != f"{marker}_{bindings['exit_code']}":
            return False, "wrapper marker invalid"
        if marker in " ".join(str(x) for x in startup.get("argv") or []) or marker in bindings["trigger"] or marker in bindings["commands"]["hp"]:
            return False, "wrapper marker not out-of-band"
        run_found = find_run(bindings, startup)
        if not run_found:
            return False, "matching original hp run missing"
        run_path, run, ready, config = run_found
        result = common.load_json(run_path / "result.json")
        if not isinstance(result, dict):
            return False, "original result not published"
        if result.get("run_id") != run.get("id") or result.get("child") != ready.get("child"):
            return False, "result run/child identity mismatch"
        if result.get("code") != bindings["exit_code"] or result.get("signal") is not None or result.get("drained") is not True:
            return False, "original exit/drain result mismatch"
        if result.get("hint") != hint_line:
            return False, "actual resume hint not captured from original stdout"
        if any((run_path / f"{name}.json").is_file() for name in ("failure", "withdrawn", "stop")):
            return False, "failure/withdrawal/stop flag appeared"
        if common.process_matches(ready.get("child")):
            return False, "original fixture still live after completion"
        buffer_lines = observer.get("buffer_lines") or []
        visible = observer.get("visible_lines") or []
        if marker_counts(buffer_lines, final_marker) != 1:
            return False, "final marker not exactly once in local buffer"
        if marker_counts(buffer_lines, hint_line) != 1:
            return False, "emitted hint not exactly once in local buffer"
        if marker_counts(buffer_lines, marker_line) != 1:
            return False, "wrapper return marker not exactly once in local buffer"
        i_final = buffer_lines.index(final_marker)
        i_hint = buffer_lines.index(hint_line)
        i_marker = buffer_lines.index(marker_line)
        if not (i_final < i_hint < i_marker):
            return False, "local output/wrapper return ordering not final -> hint -> wrapper"
        if final_marker not in visible or hint_line not in visible or marker_line not in visible:
            return False, "final/hint/wrapper return output not retained in visible same buffer"
        return True, "local final output/hint delivered before wrapper return status; original exited with status"
    return False, "unknown condition"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bindings", required=True)
    parser.add_argument("--condition", choices=("established", "finished"), required=True)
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
