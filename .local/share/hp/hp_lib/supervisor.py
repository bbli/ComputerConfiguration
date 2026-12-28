"""Herdr-owned pane command: owns the original agent, PTYs, wait and stdout tap."""
import errno
import fcntl
import os
import pty
import re
import selectors
import subprocess
import termios
import time
from pathlib import Path

from .herdr import Herdr, HpError
from .agent_status import AgentStatusReporter
from .output import OutputRelay
from .state import file_lock, process_identity, read_json, wait_json, write_json
from .stopping import OwnedGroupStopper, process_record
from .terminal import resize_pty, terminal_size, write_all

RESERVED = set("TERM COLORTERM TERM_PROGRAM TERM_PROGRAM_VERSION LINES COLUMNS PWD OLDPWD SHLVL _ ITERM_SESSION_ID LC_TERMINAL LC_TERMINAL_VERSION WEZTERM_PANE KITTY_WINDOW_ID WT_SESSION TMUX TMUX_PANE STY ZELLIJ ZELLIJ_SESSION_NAME ZELLIJ_PANE_ID CODEX_THREAD_ID OMPCODE CLAUDECODE CLAUDE_CODE_CHILD_SESSION CLAUDE_CODE_SESSION_ID CLAUDE_CODE_MESSAGING_TOKEN".split())
TERMINAL_KEYS = ("TERM", "COLORTERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION")
ANSI = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")


def application_environment(env):
    return {key: value for key, value in env.items() if key not in RESERVED and not key.startswith(("HERDR_", "HP_"))}


def agent_environment(application, config):
    env = dict(application)
    env.update({key: value for key, value in os.environ.items() if key in TERMINAL_KEYS or key.startswith("HERDR_")})
    env.update(HERDR_ENV="1", HERDR_SOCKET_PATH=config["socket"], HERDR_WORKSPACE_ID=config["workspace_id"], HERDR_TAB_ID=config["tab_id"], HERDR_PANE_ID=config["pane_id"], HERDR_TERMINAL_ID=config["terminal_id"], PWD=config["cwd"])
    return env


def resume_hint(stdout_tail, is_pi):
    if not is_pi:
        return None
    # Accept only an actual complete final stdout line, never reconstruct
    # session values from metadata. Earlier rendered prompts aren't a result.
    clean = ANSI.sub(b"", stdout_tail).replace(b"\r\n", b"\n")
    lines = clean.split(b"\n")
    if clean.endswith(b"\n"):
        for line in reversed(lines[:-1]):
            if not line.strip():
                continue
            if line.startswith(b"To resume this session: "):
                return line.decode("utf-8", "replace")
            break
    return None


def spawn_agent(request, config):
    stdout_master, stdout_slave = pty.openpty()
    stderr_master, stderr_slave = pty.openpty()
    cols, rows = request.get("size") or terminal_size()
    resize_pty(stdout_master, cols, rows)
    resize_pty(stderr_master, cols, rows)

    def child_session():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    try:
        child = subprocess.Popen([request["executable"], *request["argv"]], cwd=config["cwd"], env=agent_environment(request["environment"], config), stdin=stdout_slave, stdout=stdout_slave, stderr=stderr_slave, preexec_fn=child_session, close_fds=True)
    except BaseException:
        for fd in (stdout_master, stdout_slave, stderr_master, stderr_slave):
            os.close(fd)
        raise
    os.close(stdout_slave)
    os.close(stderr_slave)
    return child, stdout_master, stderr_master


def relay_agent(child, stdout_master, stderr_master, run_path, output=None, initial_size=None):
    """Wait and drain are distinct: child exit does not imply PTY EOF."""
    selector = selectors.DefaultSelector()
    selector.register(0, selectors.EVENT_READ, "input")
    selector.register(stdout_master, selectors.EVENT_READ, "stdout")
    selector.register(stderr_master, selectors.EVENT_READ, "stderr")
    output_fds = {stdout_master, stderr_master}
    tail = bytearray()
    size = initial_size
    last_output = time.monotonic()
    exited_at = None
    try:
        while child.poll() is None or output_fds:
            if output:
                output.service()
            if child.poll() is not None:
                if exited_at is None:
                    exited_at = time.monotonic()
                # Original process writes precede its observed exit. Drain the
                # queued PTY bytes after reap, not an unrelated descendant's
                # lifetime: inherited slave handles may never produce EOF.
                if not (output and output.paused) and time.monotonic() - max(exited_at, last_output) >= 0.3:
                    break
            if read_json(run_path / "stop.json"):
                # The independent stopper owns deadlines/reap; this loop must not
                # wait for an abandoned screen handoff after destructive abort.
                if output and output.paused:
                    output.disconnect()
            # Keep initial caller dimensions until first control acquisition;
            # do not turn backing-layout geometry into a spurious Pi redraw.
            current_size = terminal_size()
            if (not output or output.subscribed) and not (output and output.paused) and current_size != size:
                for fd in output_fds:
                    resize_pty(fd, *current_size)
                size = current_size
            if output and output.paused:
                # Avoid spinning on unread child output during a screen handoff.
                import select
                readable, _, _ = select.select([0], [], [], 0.05)
                events = [(selector.get_key(0), selectors.EVENT_READ)] if readable else []
            else:
                events = selector.select(0.1)
            for key, _ in events:
                if output and output.paused and key.data != "input":
                    continue
                try:
                    data = os.read(key.fd, 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    data = b""
                if not data:
                    selector.unregister(key.fd)
                    output_fds.discard(key.fd)
                    continue
                if key.data == "input":
                    if output:
                        data = output.backing_input(data)
                    if data and child.poll() is None and stdout_master in output_fds:
                        try:
                            write_all(stdout_master, data)
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                else:
                    last_output = time.monotonic()
                    if key.data == "stdout":
                        tail.extend(data)
                        if len(tail) > 1024 * 1024:
                            del tail[:-1024 * 1024]
                    write_all(1, data)
                    if output:
                        output.publish(data)
        return child.wait(), bytes(tail)
    finally:
        selector.close()
        os.close(stdout_master)
        os.close(stderr_master)


def supervise(run_path):
    run_path = Path(run_path)
    identity = process_identity()
    write_json(run_path / "supervisor.json", identity)
    request = wait_json(run_path / "request.json")
    (run_path / "request.json").unlink()  # secret snapshot no longer stored
    config = wait_json(run_path / "config.json", timeout=30)
    api = Herdr(config["socket"])
    saved = termios.tcgetattr(0)
    # Preserve child's control-key semantics: the supervisor's outer terminal
    # must not interpret ^C/^D; the agent chooses its own inner PTY modes.
    import tty
    tty.setraw(0)
    child = None
    output = None
    try:
        output = OutputRelay(run_path, config["id"])
        with file_lock(run_path / "admission.lock"):
            if read_json(run_path / "withdrawn.json") or read_json(run_path / "retirement.json"):
                raise HpError("original admission withdrawn")
            current = read_json(run_path / "run.json", config)
            panes = api.call("pane.list")["panes"]
            hosts = set(current.get("origin_hosts", []))
            if not any(pane["tab_id"] == current["origin_tab_id"] for pane in panes):
                relocated = [pane for pane in panes if pane["terminal_id"] in hosts]
                if not relocated:
                    write_json(run_path / "withdrawn.json", {"run_id": config["id"], "reason": "origin absent before admission"})
                    raise HpError("origin absent before original admission")
                if (len({pane["tab_id"] for pane in relocated}) != 1
                        or any(pane["workspace_id"] != config["workspace_id"] for pane in relocated)):
                    raise HpError("origin cause unresolved before original admission")
            child, stdout_fd, stderr_fd = spawn_agent(request, config)
            record = process_record(child.pid)
            child_identity = {"pid": child.pid, "start": record["start"]} if record else None
            ready = {"supervisor": identity, "child": child_identity, "run_id": config["id"]}
            write_json(run_path / "admission.json", ready)
            stopper = OwnedGroupStopper(child, child_identity, run_path, config["id"])
            stopper.start()
        # Admission precedes readiness; retirement of an unpublished child still
        # has the actual original identity and independent termination owner.
        if read_json(run_path / "withdrawn.json") or read_json(run_path / "retirement.json"):
            write_json(run_path / "stop.json", {"run_id": config["id"]})
        write_json(run_path / "ready.json", ready)
        try:
            api.call("pane.report_agent", pane_id=config["pane_id"], source="hp:" + config["id"], agent=config["kind"], state="unknown")
            api.call("agent.rename", target=config["pane_id"], name=config["name"])
        except (HpError, OSError) as error:
            write_json(run_path / "presentation-warning.json", {"message": str(error)})
        reporter = AgentStatusReporter(run_path, config, ready, child)
        reporter.start()
        try:
            code, stdout_tail = relay_agent(child, stdout_fd, stderr_fd, run_path, output, request.get("size"))
        finally:
            reporter.stop()
        result = {"run_id": config["id"], "child": ready["child"], "code": code if code >= 0 else 128 - code, "signal": -code if code < 0 else None, "hint": resume_hint(stdout_tail, request["is_pi"]), "drained": True}
        write_json(run_path / "result.json", result)
        output.finish(result)
    except Exception as error:
        write_json(run_path / "failure.json", {"message": f"supervisor failed: {type(error).__name__}", "child_admitted": child is not None})
        # Never fabricate completion or automatically kill an established child
        # because reporting/capture failed. Keep ownership available for diagnosis.
    finally:
        termios.tcsetattr(0, termios.TCSANOW, saved)
    while True:
        # Retain dedicated process identity until the CLI verifies and closes
        # the pane; no shell replacement can occupy this supervisor command.
        if output:
            output.service()
        time.sleep(0.05)
