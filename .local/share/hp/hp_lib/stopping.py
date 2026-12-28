"""Independent, identity-pinned stopping of the original Linux process group.

Capture completion belongs to the relay. Explicit stop completion belongs here:
outer-terminal backpressure and client handoffs must not prevent stop/reap.
"""
import os
import signal
import threading
import time
from pathlib import Path

from .state import read_json, write_json


def process_record(pid):
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        fields = text[text.rfind(")") + 2:].split()
        return {"pid": int(pid), "start": fields[19], "state": fields[0],
                "group": int(fields[2]), "session": int(fields[3])}
    except FileNotFoundError:
        return None


def same_process(record, identity):
    return bool(record and identity and record["pid"] == identity["pid"]
                and record["start"] == identity["start"])


class OwnedGroupStopper:
    """Retain live generation anchors; never signal a bare recycled PGID."""
    def __init__(self, child, identity, path, run_id):
        self.child = child
        self.identity = identity
        self.path = path
        self.run_id = run_id
        self.members = {}
        self.handles = {}
        self.started = None
        self.sent = set()
        self.group_gone = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        # Establish ownership before readiness and before another actor reaps A.
        self.observe()

    def start(self):
        self.thread.start()

    def observe(self):
        if self.group_gone:
            return []
        records = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdecimal():
                record = process_record(int(entry.name))
                if record and record["group"] == self.child.pid and record["session"] == self.child.pid:
                    records.append(record)
        anchored = any(same_process(record, self.identity)
                       or same_process(record, self.members.get(record["pid"]))
                       for record in records)
        if records and not anchored:
            raise RuntimeError("original group generation cannot be established")
        for record in records:
            if record["state"] == "Z":
                continue
            pid = record["pid"]
            if not same_process(record, self.members.get(pid)):
                # Pin first, then verify the PID/start/group relationship again.
                try:
                    handle = os.pidfd_open(pid)
                except ProcessLookupError:
                    continue
                current = process_record(pid)
                if not same_process(current, record) or current["group"] != self.child.pid or current["session"] != self.child.pid:
                    os.close(handle)
                    continue
                old = self.handles.pop(pid, None)
                if old is not None:
                    os.close(old)
                self.handles[pid] = handle
                self.members[pid] = record
        if not records:
            # Once the anchored group disappears it cannot resurrect; do not
            # later borrow an unrelated process group's recycled numeric ID.
            self.group_gone = True
        live = []
        for pid, identity in self.members.items():
            current = process_record(pid)
            if (same_process(current, identity) and current["state"] != "Z"
                    and current["group"] == self.child.pid and current["session"] == self.child.pid):
                live.append(identity)
            elif pid in self.handles:
                os.close(self.handles.pop(pid))
        return live

    def send(self, members, number):
        for member in members:
            current = process_record(member["pid"])
            if (not same_process(current, member) or current["group"] != self.child.pid
                    or current["session"] != self.child.pid or current["state"] == "Z"):
                continue
            try:
                signal.pidfd_send_signal(self.handles[member["pid"]], number)
            except ProcessLookupError:
                pass

    def publish(self, complete, reason=None):
        write_json(self.path / "stop-result.json", {
            "run_id": self.run_id, "child": self.identity,
            "complete": complete, "original_reaped": self.child.returncode is not None,
            "members": list(self.members.values()), "reason": reason, "time": time.time(),
        })

    def run(self):
        while True:
            try:
                # Observe before poll/reap: a zombie leader still pins its group.
                live = self.observe()
                requested = read_json(self.path / "stop.json")
                if requested and requested.get("run_id") == self.run_id:
                    if self.started is None:
                        self.started = time.monotonic()
                    elapsed = time.monotonic() - self.started
                    fresh = [member for member in live
                             if (member["pid"], member["start"]) not in self.sent]
                    self.send(fresh, signal.SIGTERM)
                    self.sent.update((member["pid"], member["start"]) for member in fresh)
                    if elapsed >= 1:
                        # Freeze and rescan before force, including forks during grace.
                        self.send(live, signal.SIGSTOP)
                        live = self.observe()
                        self.send(live, signal.SIGSTOP)
                        frozen = [process_record(member["pid"]) for member in live]
                        if all(record is None or record["state"] in ("T", "t", "Z") for record in frozen):
                            # Stopped members cannot fork between closure scan and kill.
                            closed = self.observe()
                            if {(m["pid"], m["start"]) for m in closed} <= {(m["pid"], m["start"]) for m in live}:
                                self.send(closed, signal.SIGKILL)
                        if elapsed >= 4:
                            # Uninterruptible members can prevent freezing; force
                            # known identities, then retain incomplete if needed.
                            self.send(self.observe(), signal.SIGKILL)
                    self.child.poll()  # direct original is actually waited/reaped here
                    if not self.observe() and self.child.returncode is not None:
                        self.publish(True)
                        for handle in self.handles.values():
                            os.close(handle)
                        return
                    elif elapsed >= 5:
                        self.publish(False, "bounded stop attempt has not established group termination/reap")
                else:
                    # Do not change normal natural-exit child/capture semantics.
                    # The relay is free to reap; retained members remain anchors.
                    pass
            except (OSError, ValueError, IndexError, RuntimeError) as error:
                if read_json(self.path / "stop.json"):
                    self.publish(False, f"owned group observation/stop incomplete: {error}")
            time.sleep(0.05 if self.started is not None else 0.2)
