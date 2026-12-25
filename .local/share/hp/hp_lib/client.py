"""Disposable structured controller: original identity, first frame, local lifetime."""
import base64
import contextlib
import json
import os
import re
import selectors
import subprocess
import sys
import time
import uuid

from .herdr import HpError, cli_environment
from .state import file_lock, process_identity, read_json, validate_live_run, write_json
from .terminal import InputDecoder, LocalTerminal, terminal_size, write_all


def send_control(control, command):
    write_all(control.stdin.fileno(), json.dumps(command).encode() + b"\n")


def input_command(data, rows):
    mouse = re.fullmatch(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])", data)
    if mouse:
        flags, col, row = map(int, mouse.groups()[:3])
        modifiers = (1 if flags & 4 else 0) | (2 if flags & 8 else 0) | (4 if flags & 16 else 0)
        if flags & 64:
            return {"type": "terminal.scroll", "direction": "down" if flags & 1 else "up", "lines": 3, "column": max(col - 1, 0), "row": max(row - 1, 0), "modifiers": modifiers}
        button = ("left", "middle", "right", "left")[flags & 3]
        action = "up" if mouse[4] == b"m" else "move" if flags & 32 and flags & 3 == 3 else "drag" if flags & 32 else "down"
        return {"type": "terminal.mouse", "action": action, "button": button, "column": max(col - 1, 0), "row": max(row - 1, 0), "modifiers": modifiers}
    if data in (b"\x1b[5~", b"\x1b[6~"):
        return {"type": "terminal.scroll", "direction": "up" if data == b"\x1b[5~" else "down", "lines": max(rows - 1, 1), "source": "page_key"}
    return {"type": "terminal.input", "bytes": base64.b64encode(data).decode()}


def register_controller(path, context, token):
    with file_lock(path / "controller.lock"):
        write_json(path / "controller.json", {"token": token, "process": process_identity(), "pane_id": context["origin"]["pane_id"], "terminal_id": context["origin"]["terminal_id"]})


def clear_controller(path, token):
    with file_lock(path / "controller.lock"):
        current = read_json(path / "controller.json")
        if current and current.get("token") == token:
            (path / "controller.json").unlink(missing_ok=True)


def stop_control(control):
    if control is None:
        return
    try:
        if control.poll() is None:
            send_control(control, {"type": "terminal.release"})
    except (OSError, ValueError):
        pass
    try:
        control.stdin.close()
        control.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        # Kill only our CLI transport child, never original agent/supervisor.
        control.terminate()
        try:
            control.wait(timeout=2)
        except subprocess.TimeoutExpired:
            control.kill()
            control.wait()
    finally:
        control.stdout.close()
        control.stderr.close()


def stream_control(store, context, run, control, token, acquisition, session):
    path = store.run_path(run)
    selector = selectors.DefaultSelector()
    selector.register(control.stdout, selectors.EVENT_READ, "frames")
    selector.register(control.stderr, selectors.EVENT_READ, "errors")
    selector.register(0, selectors.EVENT_READ, "input")
    decoder = InputDecoder()
    buffer = bytearray()
    errors = bytearray()
    established = False
    acquired_at = time.monotonic()
    last_input = acquired_at
    size = terminal_size()
    try:
        with LocalTerminal():
            while True:
                result = read_json(path / "result.json")
                if result:
                    if result["run_id"] != run["id"] or not result.get("drained"):
                        raise HpError("original result identity/drain invalid")
                    if not established:
                        return "early", result, False
                    return "exit", result, True
                failure = read_json(path / "failure.json")
                if failure:
                    raise HpError(failure["message"] + "; original completion not established")
                if not established and time.monotonic() - acquired_at > 30:
                    raise HpError("attachment did not establish display/input within 30 seconds; outcome unknown")
                current_size = terminal_size()
                if current_size != size:
                    send_control(control, {"type": "terminal.resize", "cols": current_size[0], "rows": current_size[1]})
                    size = current_size
                if time.monotonic() - last_input > 0.05:
                    for _, data in decoder.flush_escape():
                        send_control(control, input_command(data, size[1]))
                for key, _ in selector.select(0.1):
                    if key.data == "input":
                        data = os.read(0, 65536)
                        if not data:
                            raise HpError("local terminal input ended; original agent not declared exited")
                        last_input = time.monotonic()
                        if not established:
                            # Do not silently admit startup input before control
                            # and actual display have established; keep it locally.
                            decoder.buffer.extend(data)
                            continue
                        for action, payload in decoder.feed(data):
                            if action == "detach":
                                return "detach", None, established
                            send_control(control, input_command(payload, size[1]))
                    elif key.data == "errors":
                        data = os.read(key.fd, 65536)
                        if not data:
                            selector.unregister(key.fileobj)
                        else:
                            errors.extend(data)
                            del errors[:-65536]
                    else:
                        data = os.read(key.fd, 65536)
                        if not data:
                            raise HpError("attachment stream ended without terminal.closed; original agent not declared exited")
                        buffer.extend(data)
                        while b"\n" in buffer:
                            line, _, remaining = buffer.partition(b"\n")
                            buffer[:] = remaining
                            try:
                                event = json.loads(line)
                            except ValueError:
                                raise HpError("invalid attachment frame; original completion unknown") from None
                            if event["type"] == "terminal.frame":
                                if not established:
                                    # Revalidate same original occupant before
                                    # publishing control to focus helper/passthrough.
                                    validate_live_run(store, context["api"], run)
                                write_all(1, base64.b64decode(event["bytes"], validate=True))
                                if not established:
                                    established = True
                                    session["established"] = True
                                    try:
                                        register_controller(path, context, token)
                                    except OSError:
                                        store.warning("focus", "controller host publication failed; focus routing incomplete")
                                    acquisition.close()
                                    for action, payload in decoder.feed(b""):
                                        if action == "detach":
                                            return "detach", None, True
                                        send_control(control, input_command(payload, size[1]))
                            elif event["type"] == "terminal.closed":
                                reason = event.get("reason") or "attachment closed without reason"
                                if reason == "terminal attach taken over":
                                    # Server-confirmed successful transfer is not
                                    # acquisition failure, even before our frame.
                                    session["transferred"] = True
                                    return "displaced", None, established
                                if reason == "detached" and established:
                                    return "detach", None, True
                                raise HpError(f"attachment failed: {reason}; original completion not established")
    finally:
        selector.close()


def attach_run(store, context, run, is_new=False):
    from .cli import cleanup_run
    path = store.run_path(run)
    token = uuid.uuid4().hex
    control = None
    established = False
    session = {"established": False, "transferred": False}
    ending = result = error = None
    acquisition = contextlib.ExitStack()
    try:
        # Serialize only request-to-first-frame acquisition, never the lifetime
        # of an interactive client: subsequent ordinary attach must take over.
        acquisition.enter_context(file_lock(path / "acquire.lock"))
        validate_live_run(store, context["api"], run)
        cols, rows = terminal_size()
        control = subprocess.Popen([context["herdr"], "terminal", "session", "control", run["terminal_id"], "--takeover", "--cols", str(cols), "--rows", str(rows)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=cli_environment(context["socket"]), start_new_session=True)
        ending, result, established = stream_control(store, context, run, control, token, acquisition, session)
    except (HpError, OSError, ValueError, KeyboardInterrupt) as caught:
        error = caught
        # Local monotonic establishment survives later controller replacement.
        established = session["established"]
    finally:
        acquisition.close()
        stop_control(control)
        clear_controller(path, token)
    if ending == "exit":
        if result.get("hint"):
            print(result["hint"], flush=True)
        if result.get("signal"):
            print(f"hp: original agent terminated by signal {result['signal']}", file=sys.stderr)
        try:
            cleanup_run(store, context["api"], run)
        except (HpError, OSError, StopIteration) as warning:
            print(f"hp: cleanup warning: {warning}", file=sys.stderr)
        return result["code"]
    if ending in ("detach", "displaced") and (established or session["transferred"]):
        if ending == "displaced":
            print("hp: controller displaced by a new attachment; backing agent retained", file=sys.stderr)
        return 0
    if is_new and not established:
        actual = read_json(path / "result.json")
        if ending == "early" or actual:
            error = HpError(f"original agent exited before first attachment (code {actual['code'] if actual else result['code']}); interactive launch failed")
        try:
            cleanup_run(store, context["api"], run, rollback=True)
        except (HpError, OSError, StopIteration) as warning:
            print(f"hp: startup cleanup incomplete; known pane {run['pane_id']}: {warning}", file=sys.stderr)
    raise HpError(str(error or "attachment failed; original process completion unknown"))
