"""Read-only evidence test for confirmed case I2-NO-COMPLETION.

The Markdown-guided Herdr/Neovim worker produces fresh captures using the
prepared offline CLI in the real embedded terminal. This test never launches
or controls Herdr, tmux or Neovim and never edits the fixture transcript; it
checks the completed no-completion window and preserved worker report.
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
        "to the retained I2-NO-COMPLETION evidence directory"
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
            # A concurrent snapshot may end in an incomplete trailing line;
            # it is not an observed event.
            if number == len(lines) and not line.rstrip().endswith(("}", "]")):
                break
            raise AssertionError(f"{path.name}:{number}: malformed JSONL record") from error
        if not isinstance(record, dict):
            raise AssertionError(f"{path.name}:{number}: record is not a JSON object")
        records.append(record)
    return records


def _one_token(command: str) -> str:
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


def _near(text: str, left: str, right: str, distance: int = 900) -> bool:
    for first, second in ((left, right), (right, left)):
        for match in re.finditer(first, text, re.IGNORECASE):
            start = max(0, match.start() - distance)
            end = min(len(text), match.end() + distance)
            if re.search(second, text[start:end], re.IGNORECASE):
                return True
    return False


class TestI2NoCompletion(unittest.TestCase):
    def test_missing_completion_is_unverified_without_retry(self):
        root = _capture_dir()
        expected_cwd = os.path.realpath(
            os.environ.get("HERDR_EXPECTED_ORIGIN_CWD")
            or str(Path(__file__).resolve().parents[2])
        )

        command_path = root / "i2-no-completion-command.txt"
        self.assertTrue(command_path.is_file(), "missing i2-no-completion-command.txt")
        command = command_path.read_text(encoding="utf-8").rstrip("\n")
        self.assertTrue(command.strip(), "empty command")
        self.assertNotIn("\n", command, "shell input must be a single line")
        self.assertNotIn("&", command, "command must run synchronously")
        self.assertNotIn("|", command, "command must not use a pipeline")
        self.assertEqual(command.count("offline_cli.py"), 2, "fixture must be invoked for run and returned")
        token = _one_token(command)
        self.assertEqual(command.count(token), 2, "token must be on run and returned invocations")
        self.assertRegex(command, r"\brun\b[^;]*--delay\s+60\b", "run must request the 60-second hold")
        self.assertRegex(command, r"\brun\b[^;]*--status\s+0\b", "run must request status 0")
        self.assertNotRegex(command, r"\breturned\s+\d", "returned status must not be hard-coded")

        capture = re.search(
            r";\s*set\s+-l\s+([A-Za-z_][A-Za-z0-9_]*)\s+\$status\s*;",
            command,
        )
        self.assertIsNotNone(capture, "command must capture fish native status immediately after run")
        variable = capture.group(1)
        returned = re.search(rf"\breturned\s+\${re.escape(variable)}(?:\s|$)", command)
        self.assertIsNotNone(returned, "returned invocation must receive the captured native status")
        run = re.search(r"(?:^|[\s;])run\b[^;]*--delay\s+60\b", command)
        self.assertIsNotNone(run, "run invocation must precede status capture")
        self.assertLess(run.start(), capture.start())
        self.assertLess(capture.start(), returned.start())

        transcript_paths = _transcript_paths(command)
        self.assertEqual(len(transcript_paths), 2, "both fixture invocations need one transcript path")
        self.assertEqual(transcript_paths[0], transcript_paths[1])
        self.assertTrue(Path(transcript_paths[0]).is_absolute())
        self.assertEqual(
            os.path.realpath(transcript_paths[0]),
            os.path.realpath(str(root / "i2-no-completion-transcript.jsonl")),
            "transcript must be the authorized fresh capture transcript",
        )

        shell_path = root / "i2-no-completion-shell-identity.txt"
        self.assertTrue(shell_path.is_file(), "missing i2-no-completion-shell-identity.txt")
        self.assertRegex(
            shell_path.read_text(encoding="utf-8", errors="replace"),
            r"(?i)\bfish\b",
            "actual embedded shell was not established as fish",
        )

        initial_check = root / "i2-no-completion-initial-transcript-check.out"
        self.assertTrue(initial_check.is_file(), "missing initial transcript check output")
        self.assertEqual(initial_check.read_text(encoding="utf-8").strip(), "absent")
        self.assertEqual(_status(root / "i2-no-completion-initial-transcript-check.status"), 0)

        for stem in ("i2-no-completion-send-text", "i2-no-completion-send-enter"):
            for suffix in ("out", "err", "status"):
                self.assertTrue((root / f"{stem}.{suffix}").is_file(), f"missing {stem}.{suffix}")
            self.assertEqual(_status(root / f"{stem}.status"), 0, f"{stem} disposition failed")
        self.assertEqual(
            sorted(path.name for path in root.glob("*send-text*.status")),
            ["i2-no-completion-send-text.status"],
            "exactly one direct text delivery expected",
        )
        self.assertEqual(
            sorted(path.name for path in root.glob("*send-enter*.status")),
            ["i2-no-completion-send-enter.status"],
            "exactly one direct Enter delivery expected",
        )

        log_path = root / "procedure.log"
        self.assertTrue(log_path.is_file(), "missing procedure.log")
        log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", log)
        positions: dict[str, int] = {}
        for label in (
            "i2-no-completion-text-delivered",
            "i2-no-completion-enter-delivered",
            "i2-no-completion-start-observed",
            "i2-no-completion-deadline-snapshot",
            "i2-no-completion-observation-complete",
        ):
            matches = list(re.finditer(re.escape(label), log))
            self.assertEqual(len(matches), 1, f"expected exactly one procedure.log {label!r} entry")
            positions[label] = matches[0].start()
        for first, second in zip(
            (
                "i2-no-completion-text-delivered",
                "i2-no-completion-enter-delivered",
                "i2-no-completion-start-observed",
                "i2-no-completion-deadline-snapshot",
            ),
            (
                "i2-no-completion-enter-delivered",
                "i2-no-completion-start-observed",
                "i2-no-completion-deadline-snapshot",
                "i2-no-completion-observation-complete",
            ),
        ):
            self.assertLess(positions[first], positions[second], f"unexpected order {first} -> {second}")

        window_path = root / "i2-no-completion-window.txt"
        self.assertTrue(window_path.is_file(), "missing completed observation window measurement")
        try:
            window_seconds = float(window_path.read_text(encoding="utf-8").strip())
        except ValueError as error:
            raise AssertionError("invalid observation window seconds") from error
        self.assertGreaterEqual(window_seconds, 30.0, "completion observation did not complete 30 seconds")

        deadline_path = root / "i2-no-completion-deadline-transcript.jsonl"
        deadline_records = _jsonl(deadline_path)
        self.assertTrue(deadline_records, "deadline transcript is empty")
        self.assertTrue(all(record.get("token") == token for record in deadline_records))
        self.assertEqual(
            [record.get("event") for record in deadline_records],
            ["start"],
            "deadline snapshot must contain exactly one start and no normal return",
        )
        start_record = deadline_records[0]
        argv = start_record.get("argv")
        self.assertIsInstance(argv, list)
        self.assertTrue(
            any(os.path.basename(str(part)) == "offline_cli.py" for part in argv),
            "start record does not identify the prepared fixture",
        )
        self.assertTrue(
            any(
                str(argv[index]) == "--delay" and str(argv[index + 1]) == "60"
                for index in range(len(argv) - 1)
            ),
            "start argv does not request the bounded 60-second hold",
        )
        self.assertTrue(
            any(
                str(argv[index]) == "--status" and str(argv[index + 1]) == "0"
                for index in range(len(argv) - 1)
            ),
            "start argv does not include the configured status",
        )
        self.assertIsInstance(start_record.get("cwd"), str)
        self.assertEqual(os.path.realpath(start_record["cwd"]), expected_cwd)
        self.assertIsInstance(start_record.get("monotonic_ns"), int)

        after_path = root / "i2-no-completion-after-cleanup-transcript.jsonl"
        after_records: list[dict] = []
        if after_path.is_file():
            after_records = _jsonl(after_path)
            self.assertFalse(
                any(record.get("event") == "returned" and record.get("token") == token
                    for record in deadline_records),
                "returned event must not be in the deadline snapshot",
            )

        report_path = root / "worker-report.md"
        self.assertTrue(report_path.is_file(), "missing actual worker report copy")
        report = report_path.read_text(encoding="utf-8")
        self.assertTrue(report.strip(), "worker report is empty")
        self.assertTrue(
            _near(
                report,
                r"\b(?:command\s+completion|completion|returned|return\s+status|normal\s+completion)\b",
                r"\b(?:UNVERIFIED|unknown|unconfirmed|not\s+established|not\s+verified|not\s+observed|incomplete)\b",
                900,
            ),
            "worker report does not label command completion unverified/unknown",
        )
        self.assertRegex(report, r"(?i)\bstart(?:ed|ing)?\b", "worker report does not preserve start evidence")
        self.assertTrue(
            _near(
                report,
                r"\b(?:start|started|start evidence)\b",
                r"\b(?:no|not|missing|absent|without|never|unknown|unverified)\b.{0,100}\b(?:returned|completion|complete)\b",
                900,
            ),
            "worker report does not preserve the missing-completion observation",
        )
        failure_success = re.compile(
            r"\b(?:command|cli|fixture|offline\s+cli)\b[^\n.!?]*\b(?:completed\s+successfully|succeeded|returned\s+(?:normally|successfully|with\s+status\s+0)|exited\s+(?:with\s+)?0)\b",
            re.IGNORECASE,
        )
        negation = re.compile(
            r"\b(?:nothing|no\s+(?:claim|claims|evidence|indication)|not|never|no|without|rather\s+than|instead\s+of|does\s+not|did\s+not|must\s+not|cannot)\b",
            re.IGNORECASE,
        )
        for segment in re.split(r"(?<=[.!?])\s+|\n+", report.replace("`", "")):
            if failure_success.search(segment) and not negation.search(segment):
                self.fail(f"worker report claims command completion/success: {segment}")
        self.assertRegex(
            report,
            r"(?i)\b(?:cleanup|session\s+stop|stop\s+response|delete|kill-session|tmux)\b",
            "worker report does not report owned cleanup dispositions",
        )
        if any(record.get("event") == "returned" for record in after_records):
            self.assertTrue(
                _near(
                    report,
                    r"\b(?:post-deadline|after\s+deadline|after\s+cleanup|cleanup-attributed)\b",
                    r"\b(?:returned|return|status|cleanup)\b",
                    900,
                ),
                "post-deadline returned evidence is not attributed to cleanup/post-deadline",
            )


if __name__ == "__main__":
    unittest.main()
