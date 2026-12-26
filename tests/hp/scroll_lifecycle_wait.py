#!/usr/bin/env python3
"""Bounded passive waits over real Neovim observers and hp private process state."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scroll_lifecycle_common as common


def find_run_a(bindings: dict):
    paths = bindings["paths"]
    startup = common.load_json(paths["a_startup"])
    store = bindings["store"]
    if isinstance(startup, dict):
        child = {"pid": startup.get("pid"), "start": str(startup.get("start"))}
        found = common.find_run_by_child(store, child)
        if found:
            return found
    # Before startup exists or as strict fallback, select only a unique run on A origin tab.
    candidates = []
    for run_path in common.run_directories(store):
        run = common.load_json(run_path / "run.json")
        ready = common.load_json(run_path / "ready.json")
        config = common.load_json(run_path / "config.json")
        if isinstance(run, dict) and isinstance(ready, dict) and isinstance(config, dict):
            if run.get("origin_tab_id") == bindings["roles"]["old"]["tab_id"]:
                candidates.append((run_path, run, ready, config))
    return candidates[0] if len(candidates) == 1 else None


def live_new_controller(bindings: dict):
    found = find_run_a(bindings)
    if not found:
        return None, "A run unavailable"
    run_path, run, ready, config = found
    controller = common.load_json(run_path / "controller.json")
    if not isinstance(controller, dict) or not isinstance(controller.get("process"), dict):
        return None, "controller missing"
    process = controller["process"]
    if not common.process_matches(process):
        return None, "controller process not live/same"
    if controller.get("pane_id") != bindings["roles"]["new"]["pane_id"] or controller.get("terminal_id") != bindings["roles"]["new"]["terminal_id"]:
        return None, "controller not at new origin pane"
    return (run_path, run, ready, config, controller), "new controller live"


def current_lines_visible(emitted: dict, record: dict) -> tuple[bool, str]:
    if not isinstance(emitted, dict) or not isinstance(record, dict):
        return False, "missing emitted or observer state"
    if record.get("terminal") is not True or record.get("mode") != "t":
        return False, "active buffer not Terminal-mode t"
    visible = record.get("visible_lines") or []
    current = emitted.get("current_lines") or []
    stale_prefix = str(emitted.get("stale_prefix") or "")
    if not current:
        return False, "missing current markers"
    if not common.marker_order_ok(visible, current, unique=True):
        return False, "current markers not visible/ordered/unique"
    if stale_prefix and any(isinstance(line, str) and line.startswith(stale_prefix) for line in visible):
        return False, "stale marker still visible"
    return True, "current markers visible in order once, stale absent"


def evaluate(condition: str, bindings: dict, args: argparse.Namespace):
    capture = Path(bindings["capture_dir"]).resolve()
    paths = bindings["paths"]
    roles = bindings["roles"]
    emitted_a = common.load_json(paths["a_emitted"])
    startup_a = common.load_json(paths["a_startup"])
    emitted_b = common.load_json(paths["b_emitted"])
    startup_b = common.load_json(paths["b_startup"])
    if condition == "shell-new":
        rec = common.latest_observer(roles["new"]["observer"])
        ok = bool(isinstance(rec, dict) and rec.get("terminal") is True and rec.get("mode") == "t" and int(rec.get("job_pid") or 0) > 0)
        return ok, "new clean Neovim Terminal-mode ready" if ok else "new shell not ready"
    if condition == "old-current":
        rec = common.latest_observer(roles["old"]["observer"])
        if not isinstance(startup_a, dict) or not isinstance(emitted_a, dict):
            return False, "old fixture ledgers missing"
        ok, why = current_lines_visible(emitted_a, rec)
        if not ok:
            return False, why
        journal = common.parse_fixture_input(paths["a_input"], startup_a)
        if not journal["exists"] or journal["byte_length"] != 0 or not journal["identity_and_shape_valid"]:
            return False, "old original input not empty/valid"
        status = Path(paths["old_status"])
        if status.exists():
            return False, "old wrapper returned before takeover"
        return True, "old Genuine current screen visible and original silent"
    if condition == "b-current":
        rec = common.latest_observer(roles["b"]["observer"])
        if not isinstance(startup_b, dict) or not isinstance(emitted_b, dict):
            return False, "B fixture ledgers missing"
        ok, why = current_lines_visible(emitted_b, rec)
        if not ok:
            return False, why
        journal = common.parse_fixture_input(paths["b_input"], startup_b)
        if not journal["exists"] or journal["byte_length"] != 0 or not journal["identity_and_shape_valid"]:
            return False, "B original input not empty/valid"
        if Path(paths["b_status"]).exists():
            return False, "B wrapper returned unexpectedly"
        return True, "B current screen visible and silent"
    if condition == "takeover":
        pre_new = common.load_json(args.pre_new)
        if not isinstance(pre_new, dict):
            return False, "pre-new baseline snapshot missing"
        facts = {item["label"]: item for item in pre_new.get("identity_facts") or [] if isinstance(item, dict) and item.get("label")}
        old = facts.get("old_client")
        if not old:
            return False, "old_client baseline missing"
        found = find_run_a(bindings)
        if not found:
            return False, "A run unavailable"
        run_path, run, ready, config = found
        if pre_new.get("run_a_id") and run.get("id") != pre_new.get("run_a_id"):
            return False, "A run id changed"
        controller = common.load_json(run_path / "controller.json")
        if not isinstance(controller, dict) or not isinstance(controller.get("process"), dict):
            return False, "new controller missing"
        process = controller["process"]
        if not common.process_matches(process):
            return False, "new controller not live/same"
        if process.get("pid") == old.get("pid") and str(process.get("start")) == str(old.get("start")):
            return False, "controller is still old client"
        if controller.get("pane_id") != roles["new"]["pane_id"] or controller.get("terminal_id") != roles["new"]["terminal_id"]:
            return False, "controller not at new origin pane/terminal"
        if common.process_matches({"pid": old.get("pid"), "start": str(old.get("start"))}):
            return False, "old client still live"
        for label, fact in facts.items():
            if label.startswith("old_client_control_") and common.process_matches({"pid": fact.get("pid"), "start": str(fact.get("start"))}):
                return False, f"old control still live: {label}"
        old_run = next((item for item in pre_new.get("runs") or [] if (item.get("run") or {}).get("id") == run.get("id")), None)
        if not old_run:
            return False, "pre-new run records missing"
        old_ready = old_run.get("ready") or {}
        if ready.get("child") != old_ready.get("child") or ready.get("supervisor") != old_ready.get("supervisor"):
            return False, "original child/supervisor identity changed"
        if not common.process_matches(ready.get("child")) or not common.process_matches(ready.get("supervisor")):
            return False, "original child/supervisor not live"
        for key in ("pane_id", "tab_id", "terminal_id", "name"):
            if run.get(key) != (old_run.get("run") or {}).get(key):
                return False, f"run/backing {key} changed"
        old_config = old_run.get("config") or {}
        if config.get("terminal_id") != old_config.get("terminal_id"):
            return False, "backing terminal changed"
        if any((Path(run_path) / f"{name}.json").is_file() for name in ("result", "failure", "withdrawn", "stop")):
            return False, "completion/failure/cleanup flag appeared"
        rows = common.all_stats()
        controls = common.controls_for_client(rows, process, config.get("terminal_id"))
        if not controls:
            return False, "new control transport descendant absent"
        if Path(paths["new_status"]).exists():
            return False, "new client returned unexpectedly"
        old_token = ((old_run.get("controller") or {}).get("token_sha256"))
        current_token = common.sha256_bytes(str(controller.get("token")).encode()) if isinstance(controller.get("token"), str) else None
        if not current_token or current_token == old_token:
            return False, "new controller token not distinct"
        return True, "new controller at same-origin sibling owns same original; old client/control gone"
    if condition == "old-return":
        status = Path(paths["old_status"])
        if not status.is_file() or status.read_text(encoding="utf-8", errors="replace").strip() != "0":
            return False, "old exact status 0 not recorded"
        rec = common.latest_observer(roles["old"]["observer"])
        if not isinstance(rec, dict):
            return False, "old observer missing"
        text = common.all_buffer_text(rec)
        if bindings["old_notice"] not in text:
            return False, "displacement notice not in old buffer"
        if "LIFEOLD_RETURNED_0" not in text:
            return False, "old wrapper return marker missing"
        if rec.get("mode") != "t" or rec.get("terminal") is not True:
            return False, "old editor not Terminal-mode after return"
        found, why = live_new_controller(bindings)
        if not found:
            return False, why
        return True, "old status 0, notice and wrapper marker visible, new controller live"
    if condition == "new-current":
        found, why = live_new_controller(bindings)
        if not found:
            return False, why
        rec = common.latest_observer(roles["new"]["observer"])
        ok, why = current_lines_visible(emitted_a, rec)
        if not ok:
            return False, why
        journal = common.parse_fixture_input(paths["a_input"], startup_a)
        if journal["byte_length"] != 0 or not journal["identity_and_shape_valid"]:
            return False, "original input not empty before typed test input"
        return True, "restored current screen visible at new terminal before subsequent output"
    if condition == "geometry":
        found, why = live_new_controller(bindings)
        if not found:
            return False, why
        run_path, run, ready, config, controller = found
        client = controller["process"]
        supervisor = ready.get("supervisor")
        client_size = common.tty_size(client.get("pid"), client.get("start"))
        supervisor_size = common.tty_size(supervisor.get("pid"), supervisor.get("start")) if isinstance(supervisor, dict) else {"ok": False}
        new_rec = common.latest_observer(roles["new"]["observer"])
        job_pid = new_rec.get("job_pid") if isinstance(new_rec, dict) else None
        job_size = common.tty_size(job_pid)
        fixture_size = common.load_json(paths["a_size"])
        if not isinstance(startup_a, dict) or not isinstance(fixture_size, dict):
            return False, "fixture startup/size ledger missing"
        if fixture_size.get("pid") != startup_a.get("pid") or str(fixture_size.get("start")) != str(startup_a.get("start")) or fixture_size.get("nonce") != startup_a.get("nonce"):
            return False, "fixture size ledger identity mismatch"
        ok_sizes = [s for s in (client_size, supervisor_size, job_size) if s.get("ok")]
        if len(ok_sizes) != 3:
            return False, "one or more live geometry samples unavailable"
        target = (int(client_size["rows"]), int(client_size["cols"]))
        if any((int(s["rows"]), int(s["cols"])) != target for s in ok_sizes):
            return False, "new client/supervisor/terminal job geometry not yet equal"
        if not fixture_size.get("ok") or (int(fixture_size.get("rows") or 0), int(fixture_size.get("cols") or 0)) != target:
            return False, "fixture PTY geometry not yet equal"
        old_base = common.load_json(args.old_base)
        pre_new = common.load_json(args.pre_new)
        def geo_from(obs, key):
            if not isinstance(obs, dict):
                return None
            item = ((obs.get("geometry") or {}).get("processes") or {}).get(key)
            if isinstance(item, dict) and item.get("ok"):
                return (int(item["rows"]), int(item["cols"]))
            return None
        old_geom = geo_from(old_base, "old_client")
        new1_geom = geo_from(pre_new, "terminal_job_new")
        if old_geom is None or new1_geom is None:
            return False, "baseline geometry missing"
        if target == old_geom or target == new1_geom:
            return False, "resized geometry not distinct from baseline"
        return True, f"new client/supervisor/terminal job/fixture agree at {target}, distinct old={old_geom} new1={new1_geom}"
    if condition == "new-output":
        found, why = live_new_controller(bindings)
        if not found:
            return False, why
        response = common.load_json(paths["a_response"])
        if not isinstance(response, dict) or response.get("emitted") is not True:
            return False, "genuine fixture response not emitted"
        if not isinstance(startup_a, dict) or response.get("pid") != startup_a.get("pid") or str(response.get("start")) != str(startup_a.get("start")) or response.get("nonce") != startup_a.get("nonce"):
            return False, "response ledger identity mismatch"
        rec = common.latest_observer(roles["new"]["observer"])
        if not isinstance(rec, dict) or rec.get("mode") != "t" or rec.get("terminal") is not True:
            return False, "new active terminal not t"
        lines = rec.get("buffer_lines") or []
        visible = rec.get("visible_lines") or []
        current = (emitted_a or {}).get("current_lines") or []
        new_lines = response.get("new_lines") or []
        late = response.get("new_late")
        if not current or not new_lines or not late:
            return False, "missing current/new marker lists"
        all_markers = current + new_lines + [late]
        if not common.marker_order_ok(lines, all_markers, unique=True):
            return False, "current/new markers missing, duplicated or out of order"
        if not any(common.marker_matches(line, late) for line in visible):
            return False, "new late marker not visible at tail"
        payload = str(response.get("typed_payload") or "").encode("ascii")
        allowed = [payload + ending for ending in (b"\n", b"\r", b"\r\n")]
        journal = common.parse_fixture_input(paths["a_input"], startup_a)
        import base64
        data = base64.b64decode(journal.get("bytes_b64") or "", validate=True)
        if not journal["identity_and_shape_valid"] or data not in allowed:
            return False, "original stdin does not contain exact typed payload/line ending"
        return True, "current baseline and new genuine output present in order once; late visible; exact input"
    if condition == "normal":
        rec = common.latest_observer(roles["new"]["observer"])
        ok = bool(isinstance(rec, dict) and rec.get("terminal") is True and rec.get("mode") in ("n", "nt"))
        return ok, "new Neovim Normal/Terminal-Normal mode" if ok else "not Normal mode"
    if condition == "scroll-up":
        rec = common.latest_observer(roles["new"]["observer"])
        if not isinstance(rec, dict) or rec.get("mode") not in ("n", "nt"):
            return False, "not in Normal/Terminal-Normal mode"
        if args.before_topline is None or int(rec.get("topline") or 0) >= args.before_topline:
            return False, "topline did not move backward"
        response = common.load_json(paths["a_response"]) or {}
        markers = list(response.get("new_lines") or []) + [response.get("new_late")]
        visible = rec.get("visible_lines") or []
        if not any(common.marker_matches(line, marker) for line in visible for marker in markers if marker):
            return False, "no subsequent genuine new marker visible"
        return True, "native Ctrl+B moved viewport upward to new original output"
    if condition == "old-shell":
        found, why = live_new_controller(bindings)
        if not found:
            return False, why
        rec = common.latest_observer(roles["old"]["observer"])
        if not isinstance(rec, dict) or rec.get("mode") != "t" or rec.get("terminal") is not True:
            return False, "old editor not live Terminal-mode"
        text = common.all_buffer_text(rec)
        if bindings["old_shell_marker"] not in text:
            return False, "executed shell return marker absent"
        status = Path(paths["old_status"])
        if not status.is_file() or status.read_text(encoding="utf-8", errors="replace").strip() != "0":
            return False, "old status changed from 0"
        return True, "old shell executed harmless command and remains usable"
    return False, f"unknown condition {condition}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bindings", required=True)
    parser.add_argument("--condition", required=True, choices=(
        "shell-new", "old-current", "b-current", "takeover", "old-return", "new-current",
        "geometry", "new-output", "normal", "scroll-up", "old-shell",
    ))
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--before-topline", type=int)
    parser.add_argument("--pre-new", default=None)
    parser.add_argument("--old-base", default=None)
    args = parser.parse_args()
    bindings = common.load_json(args.bindings)
    if not isinstance(bindings, dict):
        raise SystemExit("bindings unavailable")
    capture = Path(bindings["capture_dir"])
    if args.pre_new is None:
        args.pre_new = str(capture / "lifecycle-pre-new-observation.json")
    if args.old_base is None:
        args.old_base = str(capture / "lifecycle-old-base-observation.json")
    started_mono = time.monotonic()
    deadline = started_mono + args.timeout
    started = time.time()
    matched = False
    reason = "not evaluated"
    while True:
        try:
            matched, reason = evaluate(args.condition, bindings, args)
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
        "before_topline": args.before_topline,
        "pre_new": args.pre_new,
        "old_base": args.old_base,
    }
    common.atomic_json(args.out, value)
    print(json.dumps({"condition": args.condition, "matched": matched, "reason": reason}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
