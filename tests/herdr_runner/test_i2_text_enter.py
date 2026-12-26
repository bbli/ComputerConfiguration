"""Read-only evidence test for confirmed case I2-TEXT-THEN-ENTER.

The Markdown-guided Herdr/Neovim worker produces fresh captures under
CAPTURE_DIR using the prepared offline CLI in the real embedded terminal.
This test never launches or controls Herdr, tmux or Neovim and never edits
the fixture transcript; it validates the retained attempt evidence only.
"""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path

LITERAL = "two words; $HOME 'quoted'"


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
        "to the retained I2-TEXT-THEN-ENTER evidence directory"
    )


def _status(path: Path) -> int:
    if not path.is_file():
        raise AssertionError(f"missing status artifact {path.name}")
    raw = path.read_text(encoding="utf-8").strip()
    try:
        return int(raw)
    except ValueError as error:
        raise AssertionError(f"invalid status in {path.name}: {raw!r}") from error


def _jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        raise AssertionError(f"missing JSONL artifact {path.name}")
    lines = path.read_text(encoding="utf-8").splitlines()
    records: list[dict] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError as error:
            raise AssertionError(f"{path.name}:{number}: malformed JSONL record") from error
        if not isinstance(record, dict):
            raise AssertionError(f"{path.name}:{number}: record is not a JSON object")
        records.append(record)
    return records


def _invocation_token(command: str) -> str:
    matches = re.findall(r"--token\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", command)
    values = [next(group for group in match if group) for match in matches]
    if len(values) != 2 or not values[0] or values[0] != values[1]:
        raise AssertionError("both fixture invocations need one nonempty matching token")
    return values[0]


def _transcript_paths(command: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r"--transcript\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))", command):
        found.append(next(group for group in match.groups() if group))
    return found


class TestI2TextEnter(unittest.TestCase):
    def test_text_only_then_single_submission(self):
        root = _capture_dir()
        expected_cwd = os.environ.get("HERDR_EXPECTED_ORIGIN_CWD") or str(
            Path(__file__).resolve().parents[2]
        )
        expected_cwd = os.path.realpath(expected_cwd)

        command_path = root / "i2-command.txt"
        self.assertTrue(command_path.is_file(), "missing i2-command.txt")
        command = command_path.read_text(encoding="utf-8").rstrip("\n")
        self.assertTrue(command.strip(), "empty command")
        self.assertNotIn("\n", command, "shell input must be a single line")

        shell_path = root / "i2-shell-identity.txt"
        self.assertTrue(shell_path.is_file(), "missing i2-shell-identity.txt")
        shell_identity = shell_path.read_text(encoding="utf-8", errors="replace")
        self.assertRegex(shell_identity, r"(?i)\bfish\b", "actual embedded shell was not established as fish")

        token = _invocation_token(command)
        expected_literal_fragment = "run --status 0 -- 'two words; $HOME \\'quoted\\''"
        self.assertIn(expected_literal_fragment, command)
        self.assertEqual(command.count("offline_cli.py"), 2, "fixture must be invoked for run and returned")
        self.assertEqual(command.count(token), 2, "token must be on run and returned invocations")
        self.assertNotIn("&", command, "command must run synchronously")
        self.assertNotIn("|", command, "command must not use a pipeline")
        self.assertNotRegex(command, r"\breturned\s+0\b", "returned status must not be hard-coded")

        capture = re.search(
            r";\s*set\s+-l\s+([A-Za-z_][A-Za-z0-9_]*)\s+\$status\s*;",
            command,
        )
        self.assertIsNotNone(capture, "command must capture fish native status immediately after run")
        variable = capture.group(1)
        returned = re.search(
            rf"\breturned\s+\${re.escape(variable)}(?:\s|$)",
            command,
        )
        self.assertIsNotNone(returned, "returned invocation must receive the captured native status")
        run_position = command.find("run --status 0 -- ")
        self.assertGreaterEqual(run_position, 0)
        self.assertLess(run_position, capture.start())
        self.assertLess(capture.start(), returned.start())

        transcript_paths = _transcript_paths(command)
        self.assertEqual(len(transcript_paths), 2, "both fixture invocations need one transcript path")
        self.assertEqual(transcript_paths[0], transcript_paths[1])
        self.assertTrue(Path(transcript_paths[0]).is_absolute())
        self.assertEqual(
            os.path.realpath(transcript_paths[0]),
            os.path.realpath(str(root / "i2-transcript.jsonl")),
            "transcript must be the authorized fresh capture transcript",
        )

        initial_check = root / "i2-initial-transcript-check.out"
        self.assertTrue(initial_check.is_file(), "missing initial transcript check output")
        self.assertEqual(initial_check.read_text(encoding="utf-8").strip(), "absent")
        self.assertEqual(_status(root / "i2-initial-transcript-check.status"), 0)

        for stem in ("i2-send-text", "i2-send-enter"):
            for suffix in ("out", "err", "status"):
                self.assertTrue((root / f"{stem}.{suffix}").is_file(), f"missing {stem}.{suffix}")
            self.assertEqual(_status(root / f"{stem}.status"), 0, f"{stem} disposition failed")

        send_text_statuses = sorted(path.name for path in root.glob("*send-text*.status"))
        send_enter_statuses = sorted(path.name for path in root.glob("*send-enter*.status"))
        self.assertEqual(send_text_statuses, ["i2-send-text.status"], "exactly one text delivery expected")
        self.assertEqual(send_enter_statuses, ["i2-send-enter.status"], "exactly one Enter delivery expected")

        window_path = root / "i2-before-enter-window.txt"
        self.assertTrue(window_path.is_file(), "missing pre-Enter elapsed-window measurement")
        window_text = window_path.read_text(encoding="utf-8").strip()
        try:
            window_seconds = float(window_text)
        except ValueError as error:
            raise AssertionError(f"invalid pre-Enter elapsed seconds: {window_text!r}") from error
        self.assertGreaterEqual(window_seconds, 2.0, "completed pre-Enter window was shorter than 2 seconds")

        before_check = root / "i2-before-enter-transcript-check.out"
        self.assertTrue(before_check.is_file(), "missing pre-Enter transcript check output")
        before_state = before_check.read_text(encoding="utf-8").strip()
        self.assertIn(before_state, {"absent", "present"})
        self.assertEqual(_status(root / "i2-before-enter-transcript-check.status"), 0)
        before_snapshot = root / "i2-before-enter-transcript.jsonl"
        if before_state == "present":
            self.assertTrue(before_snapshot.is_file(), "present pre-Enter transcript has no retained snapshot")
            before_records = _jsonl(before_snapshot)
            self.assertFalse(
                any(record.get("token") == token and record.get("event") == "start" for record in before_records),
                "CLI start observed inside completed pre-Enter window",
            )
        else:
            if before_snapshot.exists():
                self.assertEqual(before_snapshot.read_text(encoding="utf-8").strip(), "")

        log_path = root / "procedure.log"
        self.assertTrue(log_path.is_file(), "missing procedure.log")
        log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", log)
        positions: dict[str, int] = {}
        for label in ("text-delivered", "pre-enter-check", "enter-delivered"):
            matches = list(re.finditer(re.escape(label), log))
            self.assertEqual(len(matches), 1, f"expected exactly one procedure.log {label!r} entry")
            positions[label] = matches[0].start()
        self.assertLess(positions["text-delivered"], positions["pre-enter-check"])
        self.assertLess(positions["pre-enter-check"], positions["enter-delivered"])
        self.assertIn("final-snapshot", log)

        final_records = _jsonl(root / "i2-final-transcript.jsonl")
        self.assertTrue(final_records, "final transcript is empty")
        self.assertTrue(all(record.get("token") == token for record in final_records))
        self.assertEqual(
            [record.get("event") for record in final_records],
            ["start", "returned"],
            "final transcript must contain exactly one start and one matching returned event",
        )
        start_record, returned_record = final_records
        self.assertEqual(start_record.get("values"), [LITERAL], "literal argument was not preserved")
        self.assertIsInstance(start_record.get("cwd"), str)
        self.assertEqual(os.path.realpath(start_record["cwd"]), expected_cwd)
        start_ns = start_record.get("monotonic_ns")
        returned_ns = returned_record.get("monotonic_ns")
        self.assertIsInstance(start_ns, int)
        self.assertIsInstance(returned_ns, int)
        self.assertGreaterEqual(returned_ns, start_ns)
        self.assertIs(type(returned_record.get("status")), int)
        self.assertEqual(returned_record.get("status"), 0)
        self.assertEqual(returned_record.get("token"), token)


if __name__ == "__main__":
    unittest.main()
