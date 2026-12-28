"""CLI orchestration: transparent launch, origin-scoped attach, guarded cleanup."""
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from .herdr import Herdr, HpError, socket_path
from .labels import backing_tab_label
from .state import SessionStore, private_directory, process_matches, read_json, validate_dedicated_pane, validate_live_run, write_json
from .supervisor import application_environment
from .terminal import terminal_size

HELP = """Usage:
  hp [pi arguments...]                  Launch pi through lite; attach here
  hp run <agent-executable> [args...]    Launch an explicitly selected coding agent
  hp attach                             Reattach a live run from this origin tab
  hp helper restart                     Replace this server's background helper
  hp help                               Show this wrapper help
  hp -- [literal pi arguments...]       Escape a leading wrapper word

Agents live in the same workspace's [origin tab name] tab.
No hp detach shortcut; hp attach takes over a live run from this origin tab.
Ctrl+B/F12 pass through in terminal-input mode.
Ctrl+C/Ctrl+D belong to the agent. Closing your editor does not stop it.
Launch/attach require interactive terminals; helper restart allows redirected streams.
Helper restart preserves agents/clients; don't close/move tabs/panes until it returns.
Use lite pi for print/json/rpc/help/maintenance.
Default: litellm / litellm/gpt-6.1-sol-claude-compatible[1m] (same as fish mp).
Override with --provider NAME --model MODEL; hp run commands remain explicit.
Default launches require lite and pi on caller PATH; hp run pi bypasses lite.
Requires original Herdr TUI, Linux, and Python 3.
"""
DEFAULT_PI_ARGS = (
    "--provider", "litellm",
    "--model", "litellm/gpt-6.1-sol-claude-compatible[1m]",
)
PI_VALUES = set("--provider --model --api-key --system-prompt --append-system-prompt --name -n --session --session-id --fork --session-dir --models --tools -t --exclude-tools -xt --thinking --extension -e --skill --prompt-template --theme".split())


def parse_request(argv):
    if argv and argv[0] == "--":
        return default_pi_request(argv[1:])
    if argv and argv[0] == "helper":
        if argv != ["helper", "restart"]:
            raise HpError("usage: hp helper restart", 2)
        return {"action": "helper-restart"}
    if argv and argv[0] in ("attach", "help"):
        if len(argv) != 1:
            raise HpError(f"usage: hp {argv[0]}", 2)
        return {"action": argv[0]}
    if argv and argv[0] == "run":
        if len(argv) < 2 or not argv[1]:
            raise HpError("usage: hp run <agent-executable> [arguments...]", 2)
        return {"action": "launch", "executable": argv[1], "argv": argv[2:]}
    return default_pi_request(argv)


def default_pi_request(argv):
    # Validate before adding options so leading maintenance commands stay visible.
    classify_pi(argv)
    # Like fish's mp: later user flags override the provider/model defaults.
    return {"action": "launch", "executable": "lite", "argv": ["pi", *DEFAULT_PI_ARGS, *argv]}


def classify_pi(argv):
    """Mirror known pi option-value consumption, not a token substring scan."""
    if argv and argv[0] in ("config", "install", "remove", "update", "list"):
        raise HpError("pi maintenance is not interactive hp launch; use native pi")
    index = 0
    mode = "text"
    while index < len(argv):
        arg = argv[index]
        if arg in ("--help", "-h", "--version", "-v", "--list-models"):
            raise HpError("pi informational requests are not hp launch; use native pi")
        if arg == "--export" and index + 1 < len(argv):
            raise HpError("pi export is not hp launch; use native pi")
        if arg in ("--print", "-p"):
            raise HpError("pi print mode is not supported by hp; use native pi")
        if arg == "--mode" and index + 1 < len(argv):
            index += 1
            if argv[index] in ("text", "json", "rpc"):
                mode = argv[index]
        elif arg in PI_VALUES and index + 1 < len(argv):
            index += 1
        elif arg.startswith("--") and "=" not in arg and index + 1 < len(argv):
            # Pi's unknown-extension first parse consumes only non-flag/non-file
            # values. Extension-defined arities beyond this are not inferred.
            next_arg = argv[index + 1]
            if not next_arg.startswith(("-", "@")):
                index += 1
        index += 1
    if mode != "text":
        raise HpError("pi json/rpc mode is not supported by hp; use native pi")


def preflight(request):
    if request["action"] == "launch":
        # Agent identity is separate from the executable doing provider setup.
        # Recognize only the explicit `lite pi` form, not arbitrary shell text
        # or pi-looking arguments to other executables.
        wrapped_pi = Path(request["executable"]).name == "lite" and request["argv"][:1] == ["pi"]
        request["is_pi"] = Path(request["executable"]).name == "pi" or wrapped_pi
        if request["is_pi"]:
            pi_argv = request["argv"]
            if wrapped_pi:
                # Click consumes Lite's own flag and first `--` separator;
                # classify the arguments pi receives, without rewriting launch
                # argv. Tokens after the separator are literal forwarded args.
                pi_argv = []
                lite_options = True
                for arg in request["argv"][1:]:
                    if lite_options and arg == "--":
                        lite_options = False
                    elif not (lite_options and arg == "--skip-verify"):
                        pi_argv.append(arg)
            classify_pi(pi_argv)
    if request["action"] != "helper-restart" and (not os.isatty(0) or not os.isatty(1)):
        raise HpError("hp requires terminal stdin and stdout; use native pi for streams")
    if sys.platform != "linux":
        raise HpError("hp currently requires Linux process identity support")
    if os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID"):
        raise HpError("hp must run inside an original Herdr TUI managed pane")
    cwd = os.getcwd()
    if not os.path.isdir(cwd) or not os.access(cwd, os.R_OK | os.X_OK):
        raise HpError("caller working directory is unusable")
    herdr_executable = shutil.which("herdr")
    if not herdr_executable:
        raise HpError("herdr executable not available under caller PATH")
    if request["action"] == "launch":
        executable = shutil.which(request["executable"])
        if not executable or not os.path.isfile(executable) or not os.access(executable, os.X_OK):
            raise HpError(f"agent executable unavailable: {request['executable']}")
        # Lite resolves pi itself using the retained caller PATH. Check that
        # dependency before creating any backing resources; never silently
        # bypass the provider launcher when either executable is missing.
        if wrapped_pi:
            pi = shutil.which("pi")
            if not pi or not os.path.isfile(pi) or not os.access(pi, os.X_OK):
                raise HpError("agent executable unavailable: pi (required by lite pi)")
        request["executable"] = os.path.abspath(executable)
        request["environment"] = application_environment(os.environ)
        request["size"] = terminal_size()
    path = socket_path(os.environ)
    api = Herdr(path)
    pane = api.call("pane.current", caller_pane_id=os.environ["HERDR_PANE_ID"])["pane"]
    tab = api.call("tab.get", tab_id=pane["tab_id"])["tab"]
    return {"api": api, "socket": path, "cwd": cwd, "origin": pane, "origin_label": tab["label"], "herdr": os.path.abspath(herdr_executable), "launcher": str(Path(__file__).resolve().parents[3] / "bin" / "hp")}


def allocate_run(store, context, request):
    counter = read_json(store.path / "counter.json", 0) + 1
    existing = context["api"].call("agent.list")["agents"]
    names = {agent.get("name") for agent in existing}
    while f"hp-{counter}" in names:
        counter += 1
    write_json(store.path / "counter.json", counter)
    hosts = [pane["terminal_id"] for pane in context["api"].panes(context["origin"]["workspace_id"])
             if pane["tab_id"] == context["origin"]["tab_id"]]
    run = {"id": uuid.uuid4().hex, "name": f"hp-{counter}", "origin_hosts": hosts,
           "origin_tab_id": context["origin"]["tab_id"], "workspace_id": context["origin"]["workspace_id"],
           "cwd": context["cwd"], "socket": context["socket"],
           "kind": "pi" if request["is_pi"] else Path(request["executable"]).name}
    path = private_directory(store.run_path(run))
    write_json(path / "request.json", request)
    run["command"] = [sys.executable, context["launcher"], "_supervise", str(path)]
    return run


def launch_run(store, context, request):
    api = context["api"]
    run = None
    try:
        with store.lock():
            run = allocate_run(store, context, request)
            associations = read_json(store.path / "associations.json", {})
            association = associations.get(run["origin_tab_id"])
            backing = None
            if association:
                tabs = api.tabs(run["workspace_id"])
                if any(tab["tab_id"] == association["tab_id"] for tab in tabs):
                    # Trust only retained origin association with a current hp
                    # dedicated supervisor. Equal labels never imply ownership.
                    from .reconcile import owned_backings
                    if run["origin_tab_id"] in owned_backings(store, api):
                        backing = association["tab_id"]
            layout = api.call("layout.apply", workspace_id=run["workspace_id"], tab_label=backing_tab_label(context["origin_label"]), focus=False, root={"type": "pane", "command": run["command"], "cwd": run["cwd"], "label": run["name"]})["layout"]
            pane = api.pane(layout["root"]["pane_id"])
            # First save resource identities before attempting any subsequent
            # move, so a lost response is reported with known source identity.
            run.update({key: pane[key] for key in ("pane_id", "tab_id", "terminal_id")})
            store.save_run(run)
            if backing:
                target = api.call("layout.export", tab_id=backing)["layout"]["focused_pane_id"]
                geometry = api.call("pane.layout", pane_id=target)["layout"]
                rectangle = next(item["rect"] for item in geometry["panes"] if item["pane_id"] == target)
                direction = "right" if rectangle["width"] >= 2 * rectangle["height"] else "down"
                moved = api.call("pane.move", pane_id=run["pane_id"], destination={"type": "tab", "tab_id": backing, "target_pane_id": target, "split": direction}, focus=False)["move_result"]
                if not moved["changed"]:
                    raise HpError("backing move not completed; original agent not admitted")
                pane = moved["pane"]
                run.update({key: pane[key] for key in ("pane_id", "tab_id", "terminal_id")})
                store.save_run(run)
            associations[run["origin_tab_id"]] = {"tab_id": run["tab_id"], "workspace_id": run["workspace_id"]}
            write_json(store.path / "associations.json", associations)
            # Publication boundary: supervisor may invoke agent only after final
            # backing IDs have been retained. Environment never in Herdr argv.
            write_json(store.run_path(run) / "config.json", run)
        path = store.run_path(run)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if read_json(path / "withdrawn.json") or read_json(path / "retirement.json"):
                raise HpError("origin retired during launch; original unavailable")
            failure = read_json(path / "failure.json")
            if failure:
                raise HpError(failure["message"])
            ready = read_json(path / "ready.json")
            if ready:
                return run
            time.sleep(0.03)
        raise HpError("original process publication timed out; outcome unknown")
    except (HpError, OSError, KeyError, StopIteration) as error:
        if run:
            path = store.run_path(run)
            if not (path / "config.json").exists():
                write_json(path / "withdrawn.json", {"run_id": run["id"], "reason": "setup failed before original agent admission; leftover cleanup not confirmed"})
                (path / "request.json").unlink(missing_ok=True)
                raise HpError(f"backing setup failed; original agent not admitted; known pane {run.get('pane_id', 'unknown')}, tab {run.get('tab_id', 'unknown')}; mutation completion/leftovers may be uncertain: {error}") from None
            try:
                cleanup_run(store, api, run, rollback=True)
            except (HpError, OSError) as cleanup_error:
                print(f"hp: startup cleanup incomplete: {cleanup_error}", file=sys.stderr)
        raise HpError(f"launch failed: {error}") from None


def cleanup_run(store, api, run, rollback=False):
    from .lifecycle import remove_stopped_pane, request_stop
    from .state import file_lock, refresh_run
    refresh_run(store, run)
    path = store.run_path(run)
    with file_lock(path / "cleanup.lock"):
        from .lifecycle import ready_identity
        status = read_json(path / "retirement-status.json", {})
        if read_json(path / "retirement.json"):
            if not status.get("complete"):
                raise HpError("origin retirement is independently handling this run; cleanup incomplete")
            return
        validate_dedicated_pane(store, api, run, ready_identity(store, run))
        if rollback:
            deadline = time.monotonic() + 6
            while not request_stop(store, run):
                if time.monotonic() >= deadline:
                    raise HpError("original group stop/reap incomplete; rollback incomplete")
                time.sleep(0.05)
        elif read_json(path / "result.json") is None:
            raise HpError("original process completion/capture drain not published; no cleanup")
        removed = remove_stopped_pane(store, api, run)
        if rollback and not removed:
            raise HpError(f"retained sole workspace pane {run['pane_id']}; original stopped, pane cleanup incomplete")
    with store.lock():
        associations = read_json(store.path / "associations.json", {})
        current_tabs = api.tabs(run["workspace_id"])
        if not any(item["tab_id"] == run["tab_id"] for item in current_tabs):
            if associations.get(run["origin_tab_id"], {}).get("tab_id") == run["tab_id"]:
                associations.pop(run["origin_tab_id"])
                write_json(store.path / "associations.json", associations)


def select_run(store, context):
    candidates = []
    for run in store.runs():
        if run["origin_tab_id"] != context["origin"]["tab_id"]:
            continue
        path = store.run_path(run)
        if read_json(path / "result.json") or read_json(path / "withdrawn.json") or read_json(path / "retirement.json"):
            continue
        ready = read_json(path / "ready.json")
        if ready and not process_matches(ready.get("child")):
            # A positively observed non-live original is not another candidate;
            # never infer pane cleanup/completion from this liveness check.
            continue
        # API failure is not a no-match result.
        pane, _ = validate_live_run(store, context["api"], run)
        candidates.append((run, pane))
    if not candidates:
        raise HpError("no live hp agents associated with this originating Herdr tab")
    if len(candidates) == 1:
        return candidates[0][0]
    from .picker import choose

    def read_preview(run):
        current = context["api"].pane(run["pane_id"])
        if current["terminal_id"] != run["terminal_id"]:
            raise HpError("backing identity changed")
        return context["api"].call("pane.read", pane_id=run["pane_id"], source="visible", format="ansi", strip_ansi=False)["read"]["text"]

    selected = choose(candidates, read_preview)
    if selected is None:
        return None
    run = selected[0]
    validate_live_run(store, context["api"], run)
    return run


def main(argv):
    try:
        # Internal subprocess entrypoints are deliberately separate from public
        # parser and carry only private state paths/IDs, never user environment.
        if argv and argv[0] == "_supervise" and len(argv) == 2:
            from .supervisor import supervise
            return supervise(argv[1])
        if argv and argv[0] == "_helper" and len(argv) in (3, 4):
            from .reconcile import run_helper
            return run_helper(argv[1], argv[2], argv[3] if len(argv) == 4 else None)
        request = parse_request(argv)
        if request["action"] == "help":
            print(HELP)
            return 0
        context = preflight(request)
        store = SessionStore(context["socket"])
        from .helper import HelperBusy, report_acquisition_busy, restart_helper
        if request["action"] == "helper-restart":
            return restart_helper(store, context)
        from .reconcile import ensure_helper
        try:
            ensure_helper(store, context)
        except HelperBusy as error:
            return report_acquisition_busy(store, context, error, request["action"])
        run = select_run(store, context) if request["action"] == "attach" else launch_run(store, context, request)
        if run is None:
            return 0
        from .client import attach_run
        return attach_run(store, context, run, is_new=request["action"] == "launch")
    except HpError as error:
        print(f"hp: {error}", file=sys.stderr)
        return error.code
    except (OSError, ValueError, KeyError) as error:
        print(f"hp: operation failed ({type(error).__name__}); outcome may be incomplete", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("hp: local client interrupted; established backing agents preserved", file=sys.stderr)
        return 1
