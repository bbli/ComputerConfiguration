"""Disposable structured controller: original identity, first frame, local lifetime."""
import base64
import contextlib
import json
import os
import selectors
import subprocess
import sys
import time
import uuid

from .herdr import HpError, cli_environment
from .output import connect_output, packet
from .state import file_lock, process_identity, read_json, validate_live_run, write_json
from .terminal import KEYBOARD_QUERY, InputDecoder, LocalTerminal, terminal_size, write_all


def send_control(control, command):
    write_all(control.stdin.fileno(), json.dumps(command).encode() + b"\n")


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


def stream_control(store, context, run, control, token, acquisition, session, output, ready, output_buffer):
    """One screen baseline, then contiguous original bytes and an ordered end."""
    path = store.run_path(run)
    selector = selectors.DefaultSelector()
    selector.register(control.stdout, selectors.EVENT_READ, "frames")
    selector.register(control.stderr, selectors.EVENT_READ, "errors")
    selector.register(output, selectors.EVENT_READ, "output")
    selector.register(0, selectors.EVENT_READ, "input")
    decoder = InputDecoder()
    buffer = bytearray()
    errors = bytearray()
    established = False
    acquired_at = time.monotonic()
    last_input = acquired_at
    size = terminal_size()
    position = ready["position"]

    def forward(actions):
        for _, payload in actions:
            # Local history is Neovim's, not a competing backing scroll view.
            send_control(control, {"type": "terminal.input", "bytes": base64.b64encode(payload).decode()})

    def consume_output():
        nonlocal position
        while b"\n" in output_buffer:
            line, _, rest = output_buffer.partition(b"\n")
            output_buffer[:] = rest
            event = json.loads(line)
            kind = event["type"]
            if kind == "displaced" and event.get("run_id") == run["id"]:
                session["transferred"] = True
                return "displaced", None, established
            if kind == "error":
                raise HpError("original output link failed: " + event["message"])
            if kind not in ("output", "end") or event.get("position") != position:
                raise HpError("original output link position invalid; delivery incomplete")
            if kind == "output":
                data = base64.b64decode(event["bytes"], validate=True)
                write_all(1, data)
                position += len(data)
            else:
                result = event["result"]
                retained = read_json(path / "result.json")
                original = read_json(path / "ready.json")
                if (event.get("run_id") != run["id"] or result != retained
                        or result.get("run_id") != run["id"] or not result.get("drained")
                        or not original or result.get("child") != original.get("child")):
                    raise HpError("original result identity/drain invalid")
                return "exit", result, True
        return None

    try:
        with LocalTerminal():
            while True:
                result = read_json(path / "result.json")
                if result and not established:
                    return "early", result, False
                # Once established, result.json is only capture completion.
                # The ordered output-end below is local delivery completion.
                failure = read_json(path / "failure.json")
                if failure:
                    raise HpError(failure["message"] + "; original completion not established")
                if not established and time.monotonic() - acquired_at > 30:
                    raise HpError("attachment did not establish display/input within 30 seconds; outcome unknown")
                current_size = terminal_size()
                if current_size != size:
                    send_control(control, {"type": "terminal.resize", "cols": current_size[0], "rows": current_size[1]})
                    size = current_size
                if established:
                    ending = consume_output()
                    if ending:
                        return ending
                    if time.monotonic() - last_input > 0.05:
                        forward(decoder.flush_escape())
                for key, _ in selector.select(0.05):
                    if key.data == "input":
                        data = os.read(0, 65536)
                        if not data:
                            raise HpError("local terminal input ended; original agent not declared exited")
                        last_input = time.monotonic()
                        if not established:
                            decoder.buffer.extend(data)
                        else:
                            forward(decoder.feed(data))
                    elif key.data == "output":
                        data = output.recv(65536)
                        if not data:
                            raise HpError("original output link ended; local delivery incomplete, agent completion unclaimed")
                        output_buffer.extend(data)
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
                            if event["type"] == "terminal.frame" and not established:
                                if not event.get("full"):
                                    raise HpError("initial attachment frame is not a full screen")
                                validate_live_run(store, context["api"], run)
                                if ready["snapshot"]:
                                    write_all(1, base64.b64decode(event["bytes"], validate=True))
                                    write_all(1, base64.b64decode(ready["modes"], validate=True))
                                output.sendall(packet({"type": "resume", "run_id": run["id"]}))
                                established = True
                                session["established"] = True
                                try:
                                    register_controller(path, context, token)
                                except OSError:
                                    store.warning("focus", "controller host publication failed; focus routing incomplete")
                                acquisition.close()
                                # Startup output and buffered replies/keys retain
                                # their real owner and ordering, not frame bytes.
                                ending = consume_output()
                                if ending:
                                    return ending
                                # A resumed agent need not repeat its startup
                                # query. Observe this origin after restored modes
                                # and startup bytes; never forward its replies.
                                write_all(1, KEYBOARD_QUERY)
                                forward(decoder.feed(b""))
                            elif event["type"] == "terminal.closed":
                                reason = event.get("reason") or "attachment closed without reason"
                                if reason == "terminal attach taken over":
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
    output = None
    established = False
    session = {"established": False, "transferred": False}
    ending = result = error = None
    acquisition = contextlib.ExitStack()
    try:
        # Serialize only request-to-first-frame acquisition, never the lifetime
        # of an interactive client: subsequent ordinary attach must take over.
        acquisition.enter_context(file_lock(path / "acquire.lock"))
        validate_live_run(store, context["api"], run)
        output, ready, output_buffer = connect_output(path, run, token, is_new)
        cols, rows = terminal_size()
        control = subprocess.Popen([context["herdr"], "terminal", "session", "control", run["terminal_id"], "--takeover", "--cols", str(cols), "--rows", str(rows)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=cli_environment(context["socket"]), start_new_session=True)
        ending, result, established = stream_control(store, context, run, control, token, acquisition, session, output, ready, output_buffer)
    except (HpError, OSError, ValueError, KeyboardInterrupt) as caught:
        error = caught
        # Local monotonic establishment survives later controller replacement.
        established = session["established"]
    finally:
        acquisition.close()
        if output:
            output.close()
        stop_control(control)
        clear_controller(path, token)
    if ending == "exit":
        # The actual emitted hint is already part of the delivered raw output.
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
