"""Bridge Herdr's screen classifier to the nested original's custom authority."""
import threading
import time
from pathlib import Path

from .herdr import Herdr, HpError
from .state import process_matches, read_json, validate_pane_location, write_json

STATES = frozenset(("idle", "working", "blocked", "unknown"))
IDENTITY_KEYS = ("id", "command", "terminal_id", "workspace_id", "kind", "name", "cwd", "socket")


class AgentStatusReporter:
    """Best-effort presentation only; never block PTY delivery or stop the agent."""

    def __init__(self, run_path, config, ready, child, interval=0.25):
        self.path = Path(run_path)
        self.config = config
        self.ready = ready
        self.child = child
        self.interval = interval
        self.api = Herdr(config["socket"], timeout=0.3)
        self.cancelled = threading.Event()
        self.thread = None
        self.sequence = 0  # startup's unsequenced unknown report precedes this owner
        self.last_report = None
        self.pending_idle = None
        self.last_status = None

    def start(self):
        self.thread = threading.Thread(target=self._run, name="hp-agent-status", daemon=True)
        self.thread.start()

    def stop(self):
        self.cancelled.set()
        if self.thread:
            # Each API call is bounded; cancellation is checked between calls.
            self.thread.join(timeout=1)

    def _live(self):
        return (not self.cancelled.is_set() and self.child.poll() is None
                and process_matches(self.ready.get("child"))
                and not any(read_json(self.path / name) is not None for name in
                            ("stop.json", "retirement.json", "withdrawn.json", "result.json")))

    def _status(self, **fields):
        if fields != self.last_status:
            write_json(self.path / "agent-status.json", {"run_id": self.config["id"],
                       "time": time.time(), **fields})
            self.last_status = fields

    def _location(self):
        run = read_json(self.path / "run.json")
        if not run or any(run.get(key) != self.config.get(key) for key in IDENTITY_KEYS):
            raise HpError("retained original identity changed")
        # Same-workspace hp consolidation can complete before run.json catches up.
        pane = self.api.pane(run["pane_id"])
        move = read_json(self.path / "move.json")
        if pane["tab_id"] != run["tab_id"]:
            if (not move or move.get("run_id") != run["id"]
                    or move.get("terminal_id") != run["terminal_id"]
                    or pane["tab_id"] != move.get("target_tab_id")):
                raise HpError("backing relocation is not authorized")
            run = {**run, "tab_id": pane["tab_id"]}
        if not self._live():
            return None
        # Includes terminal/workspace/tab, supervisor PID/start and command guards.
        return validate_pane_location(self.api, run, self.ready)

    def update(self):
        if not self._live():
            return
        pane = self._location()
        if pane is None or not self._live():
            return
        explain = self.api.call("agent.explain", target=pane["pane_id"])["explain"]
        if (explain.get("agent") != self.config["kind"]
                or explain.get("screen_detection_skipped")
                or explain.get("skip_state_update")
                or explain.get("state") not in STATES):
            self.pending_idle = None
            self.last_report = None  # re-evaluate after an authority/skip boundary
            self._status(ok=True, reporting=False, reason="classifier skipped or unavailable")
            return
        state = explain["state"]
        # Match Herdr's known-agent idle fallback, but never turn an empty startup
        # screen into completion. Do not guess state from input keys/output timing.
        if state == "idle" and not explain.get("visible_idle"):
            screen = self.api.call("pane.read", pane_id=pane["pane_id"], source="detection", format="text")["read"]["text"]
            if not screen.strip():
                self.pending_idle = None
                return
        # Debounce idle rather than treating a spinner's transient blank as done.
        now = time.monotonic()
        if state == "idle":
            if self.pending_idle is None:
                self.pending_idle = now
                return
            if now - self.pending_idle < 0.5:
                return
        else:
            self.pending_idle = None
        report = (pane["pane_id"], pane["terminal_id"], state)
        if report == self.last_report:
            return
        if not self._live():
            return
        current = self.api.pane(pane["pane_id"])
        if any(current[key] != pane[key] for key in ("pane_id", "terminal_id", "tab_id", "workspace_id")):
            raise HpError("backing changed during classification")
        if not self._live():
            return
        self.sequence += 1  # lost responses must not reuse a sequence
        self.api.call("pane.report_agent", pane_id=pane["pane_id"], source="hp:" + self.config["id"],
                      agent=self.config["kind"], state=state, seq=self.sequence)
        self.last_report = report
        self._status(ok=True, reporting=True, pane_id=pane["pane_id"], terminal_id=pane["terminal_id"],
                     state=state, seq=self.sequence, classifier_rule=explain.get("matched_rule"),
                     fallback_reason=explain.get("fallback_reason"))

    def _run(self):
        while not self.cancelled.is_set():
            try:
                if not self._live():
                    break
                self.update()
            except (HpError, OSError, ValueError, KeyError, TypeError) as error:
                self.pending_idle = None
                try:
                    self._status(ok=False, reporting=False, message=str(error))
                except OSError:
                    pass
            if self.cancelled.wait(self.interval):
                break
