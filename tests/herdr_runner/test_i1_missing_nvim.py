"""Read-only evidence test for confirmed case I1-MISSING-NVIM.

The execution worker follows the selected Markdown runner and produces fresh
report/evidence under CAPTURE_DIR. This test never launches or controls Herdr,
tmux or Neovim; it only checks the retained prerequisite-stop evidence.
"""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path


def _capture_dir() -> Path:
    for name in ("HERDR_RUNNER_CAPTURE_DIR", "VERIFICATION_CAPTURE_DIR", "CAPTURE_DIR"):
        value = os.environ.get(name)
        if value:
            path = Path(value)
            if not path.is_absolute() or not path.is_dir():
                raise RuntimeError(f"{name} must name an existing absolute directory")
            return path
    raise RuntimeError(
        "set HERDR_RUNNER_CAPTURE_DIR (or VERIFICATION_CAPTURE_DIR/CAPTURE_DIR) "
        "to the retained I1-MISSING-NVIM evidence directory"
    )


def _near(text: str, left: str, right: str, distance: int = 800) -> bool:
    for first, second in ((left, right), (right, left)):
        for match in re.finditer(first, text, re.IGNORECASE):
            start = max(0, match.start() - distance)
            end = min(len(text), match.end() + distance)
            if re.search(second, text[start:end], re.IGNORECASE):
                return True
    return False


def _session_entries(path: Path) -> tuple[set[str], set[tuple[str, bool]]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(doc, dict) and isinstance(doc.get("result"), dict):
        doc = doc["result"]
    sessions = doc.get("sessions") if isinstance(doc, dict) else None
    if not isinstance(sessions, list):
        raise AssertionError(f"{path.name} does not contain a sessions list")
    names: set[str] = set()
    identities: set[tuple[str, bool]] = set()
    for session in sessions:
        if not isinstance(session, dict) or not isinstance(session.get("name"), str):
            raise AssertionError(f"{path.name} contains a malformed session entry")
        names.add(session["name"])
        identities.add((session["name"], bool(session.get("default"))))
    if "default" not in names:
        raise AssertionError(f"{path.name} lacks the default enumeration entry")
    return names, identities


class TestI1MissingNvim(unittest.TestCase):
    def test_missing_nvim_stops_before_launch(self):
        root = _capture_dir()
        report_path = root / "worker-report.md"
        self.assertTrue(report_path.is_file(), "missing actual worker report copy")
        report = report_path.read_text(encoding="utf-8")
        self.assertTrue(report.strip(), "worker report is empty")

        self.assertTrue(
            _near(
                report,
                r"\b(?:nvim|neovim)\b",
                r"\bmissing\b|\bunavailable\b|\bnot found\b|\bunresolv\w*\b|\babsent\b|\bnot present\b",
            ),
            "worker report does not identify missing/unavailable Neovim",
        )
        self.assertTrue(
            _near(
                report,
                r"first unreached|unreached action|first unperformed|not attempted|not performed|stopped before|did not attempt",
                r"\blaunch\w*\b|\bstep 2\b|\btmux\b|new-session|\bTUI\b|start the interactive",
                900,
            ),
            "worker report does not name the first unreached interactive launch action",
        )

        pre_path = root / "session-list-pre.json"
        post_path = root / "session-list-post.json"
        self.assertTrue(pre_path.is_file(), "missing fresh PRE session inventory")
        self.assertTrue(post_path.is_file(), "missing fresh POST session inventory")
        pre_names, pre_identities = _session_entries(pre_path)
        post_names, post_identities = _session_entries(post_path)
        self.assertEqual(pre_names, post_names, "named Herdr session entry set changed")
        self.assertEqual(pre_identities, post_identities, "session default identities changed")

        log_path = root / "procedure.log"
        self.assertTrue(log_path.is_file(), "missing runner-authored procedure log")
        log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertTrue(log.strip(), "procedure log is empty")

        mutating = (
            r"tmux\s+(?:-L\s+\S+\s+.*?)?new-session",
            r"\bworkspace\s+create\b",
            r"\bpane\s+run\b",
            r"\bpane\s+send-text\b",
            r"\bpane\s+send-keys\b",
            r"herdr\s+--session\s+\S+",
            r"\bsession\s+(?:stop|delete)\b",
            r"\bkill-session\b",
            r"\bnvim\s+--(?:clean|headless)\b",
            r"\bheadless\s+(?:nvim|editor)\b",
            r"\bmock\s+(?:nvim|editor)\b",
        )
        negated = re.compile(
            r"\b(?:not|no|never|did not|unreached|unattempted|skipped)\b",
            re.IGNORECASE,
        )
        for line in log.splitlines():
            if any(re.search(pattern, line, re.IGNORECASE) for pattern in mutating):
                self.assertTrue(
                    negated.search(line),
                    f"procedure log records a dependent mutating/substitute action: {line}",
                )

        disallowed_names = (
            "herdr-tui.stderr",
            "herdr-stop.json",
            "herdr-delete.json",
            "tmux-kill-session.out",
            "tmux-new-session.out",
        )
        for name in disallowed_names:
            self.assertFalse((root / name).exists(), f"unexpected launch/cleanup artifact {name}")

        launch_keys = {"workspace", "root_pane", "terminal_id", "workspace_id", "tab_id"}
        for path in sorted(root.rglob("*.json")):
            if path.name in {"session-list-pre.json", "session-list-post.json"}:
                continue
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue

            def walk(value):
                if isinstance(value, dict):
                    result = value.get("result")
                    if isinstance(result, dict) and any(key in result for key in launch_keys):
                        raise AssertionError(f"unexpected launch/identity response in {path.name}")
                    if any(key in value for key in ("workspace_id", "terminal_id")):
                        raise AssertionError(f"unexpected resource identity in {path.name}")
                    for child in value.values():
                        walk(child)
                elif isinstance(value, list):
                    for child in value:
                        walk(child)

            walk(document)

        for absolute_hint in (
            "/home/ir/.local/bin/nvim",
            "/home/ir/Downloads/nvim-linux64/bin/nvim",
        ):
            for line in log.splitlines():
                if absolute_hint in line:
                    self.assertTrue(
                        negated.search(line),
                        f"procedure log records fallback Neovim path use: {line}",
                    )


if __name__ == "__main__":
    unittest.main()
