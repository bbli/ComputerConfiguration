"""Read-only evidence test for confirmed case I2-NONZERO.

The Markdown-guided Herdr/Neovim worker produces fresh captures under
CAPTURE_DIR using the prepared offline CLI in the real embedded terminal.
This test never launches or controls Herdr, tmux or Neovim; it only checks the
retained command, transcript, disposition and actual worker-report evidence.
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
        "to the retained I2-NONZERO evidence directory"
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
    records: list[dict] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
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


class TestI2Nonzero(unittest.TestCase):
    def test_actual_nonzero_status(self):
        root = _capture_dir()
        expected_cwd = os.environ.get("HERDR_EXPECTED_ORIGIN_CWD") or str(
            Path(__file__).resolve().parents[2]
        )
        expected_cwd = os.path.realpath(expected_cwd)

        command_path = root / "i2-nonzero-command.txt"
        self.assertTrue(command_path.is_file(), "missing i2-nonzero-command.txt")
        command = command_path.read_text(encoding="utf-8").rstrip("\n")
        self.assertTrue(command.strip(), "empty command")
        self.assertNotIn("\n", command, "shell input must be a single line")
        self.assertNotIn("&", command, "command must run synchronously")
        self.assertNotIn("|", command, "command must not use a pipeline")
        self.assertEqual(command.count("offline_cli.py"), 2, "fixture must be invoked for run and returned")
        token = _one_token(command)
        self.assertEqual(command.count(token), 2, "token must be on run and returned invocations")
        self.assertRegex(command, r"\brun\b[^;]*--status\s+7\b", "run must request status 7")
        self.assertNotRegex(command, r"\breturned\s+7\b", "returned status must not be hard-coded")

        capture = re.search(
            r";\s*set\s+-l\s+([A-Za-z_][A-Za-z0-9_]*)\s+\$status\s*;",
            command,
        )
        self.assertIsNotNone(capture, "command must capture fish native status immediately after run")
        variable = capture.group(1)
        returned = re.search(rf"\breturned\s+\${re.escape(variable)}(?:\s|$)", command)
        self.assertIsNotNone(returned, "returned invocation must receive the captured native status")
        run = re.search(r"(?:^|[\s;])run\b[^;]*--status\s+7\b", command)
        self.assertIsNotNone(run, "run invocation must precede status capture")
        self.assertLess(run.start(), capture.start())
        self.assertLess(capture.start(), returned.start())

        transcript_paths = _transcript_paths(command)
        self.assertEqual(len(transcript_paths), 2, "both fixture invocations need one transcript path")
        self.assertEqual(transcript_paths[0], transcript_paths[1])
        self.assertTrue(Path(transcript_paths[0]).is_absolute())
        self.assertEqual(
            os.path.realpath(transcript_paths[0]),
            os.path.realpath(str(root / "i2-nonzero-transcript.jsonl")),
            "transcript must be the authorized fresh capture transcript",
        )

        shell_path = root / "i2-nonzero-shell-identity.txt"
        self.assertTrue(shell_path.is_file(), "missing i2-nonzero-shell-identity.txt")
        self.assertRegex(
            shell_path.read_text(encoding="utf-8", errors="replace"),
            r"(?i)\bfish\b",
            "actual embedded shell was not established as fish",
        )

        initial_check = root / "i2-nonzero-initial-transcript-check.out"
        self.assertTrue(initial_check.is_file(), "missing initial transcript check output")
        self.assertEqual(initial_check.read_text(encoding="utf-8").strip(), "absent")
        self.assertEqual(_status(root / "i2-nonzero-initial-transcript-check.status"), 0)

        for stem in ("i2-nonzero-send-text", "i2-nonzero-send-enter"):
            for suffix in ("out", "err", "status"):
                self.assertTrue((root / f"{stem}.{suffix}").is_file(), f"missing {stem}.{suffix}")
            self.assertEqual(_status(root / f"{stem}.status"), 0, f"{stem} disposition failed")
        self.assertEqual(
            sorted(path.name for path in root.glob("*send-text*.status")),
            ["i2-nonzero-send-text.status"],
            "exactly one direct text delivery expected",
        )
        self.assertEqual(
            sorted(path.name for path in root.glob("*send-enter*.status")),
            ["i2-nonzero-send-enter.status"],
            "exactly one direct Enter delivery expected",
        )

        log_path = root / "procedure.log"
        self.assertTrue(log_path.is_file(), "missing procedure.log")
        log = log_path.read_text(encoding="utf-8", errors="replace")
        self.assertIn("HP_HERDR_TUI_RUNNER:", log)
        positions: dict[str, int] = {}
        for label in (
            "i2-nonzero-text-delivered",
            "i2-nonzero-enter-delivered",
            "i2-nonzero-final-snapshot",
        ):
            matches = list(re.finditer(re.escape(label), log))
            self.assertEqual(len(matches), 1, f"expected exactly one procedure.log {label!r} entry")
            positions[label] = matches[0].start()
        self.assertLess(positions["i2-nonzero-text-delivered"], positions["i2-nonzero-enter-delivered"])
        self.assertLess(positions["i2-nonzero-enter-delivered"], positions["i2-nonzero-final-snapshot"])

        final_path = root / "i2-nonzero-final-transcript.jsonl"
        transcript_path = root / "i2-nonzero-transcript.jsonl"
        final_records = _jsonl(final_path)
        self.assertTrue(final_records, "final transcript is empty")
        self.assertTrue(transcript_path.is_file(), "missing retained transcript")
        self.assertEqual(
            transcript_path.read_bytes(),
            final_path.read_bytes(),
            "final transcript copy differs from the transcript referenced by the command",
        )
        self.assertTrue(all(record.get("token") == token for record in final_records))
        self.assertEqual(
            [record.get("event") for record in final_records],
            ["start", "returned"],
            "final transcript must contain exactly one start and one matching returned event",
        )
        start_record, returned_record = final_records
        argv = start_record.get("argv")
        self.assertIsInstance(argv, list)
        self.assertTrue(
            any(os.path.basename(str(part)) == "offline_cli.py" for part in argv),
            "start record does not identify the prepared fixture",
        )
        self.assertTrue(
            any(
                str(argv[index]) == "--status" and str(argv[index + 1]) == "7"
                for index in range(len(argv) - 1)
            ),
            "start argv does not request status 7",
        )
        self.assertIsInstance(start_record.get("cwd"), str)
        self.assertEqual(os.path.realpath(start_record["cwd"]), expected_cwd)
        start_ns = start_record.get("monotonic_ns")
        returned_ns = returned_record.get("monotonic_ns")
        self.assertIsInstance(start_ns, int)
        self.assertIsInstance(returned_ns, int)
        self.assertGreaterEqual(returned_ns, start_ns)
        self.assertIs(type(returned_record.get("status")), int)
        self.assertEqual(returned_record.get("status"), 7)
        self.assertEqual(returned_record.get("token"), token)

        report_path = root / "worker-report.md"
        self.assertTrue(report_path.is_file(), "missing actual worker report copy")
        report = report_path.read_text(encoding="utf-8")
        self.assertTrue(report.strip(), "worker report is empty")
        self.assertRegex(report, r"\b7\b", "worker report does not state status 7")
        failure_words = re.compile(
            r"\b(?:fail(?:ed|ure)?|non[\s-]?zero|unsuccess(?:ful)?|error)\b",
            re.IGNORECASE,
        )
        self.assertRegex(report, failure_words, "worker report does not identify command failure")
        segments = re.split(r"(?<=[.!?])\s+|\n+", report.replace("`", ""))
        command_failure = any(
            re.search(r"\b(?:command|cli|fixture|offline|run|status|returned|exit(?:ed)?)\b", segment, re.IGNORECASE)
            and re.search(r"\b7\b", segment)
            and failure_words.search(segment)
            for segment in segments
        )
        self.assertTrue(
            command_failure,
            "worker report does not connect the command/status 7 to a failure",
        )
        negation = re.compile(
            r"\b(?:not|never|no|without|rather\s+than|instead\s+of|does\s+not|did\s+not|must\s+not|cannot)\b",
            re.IGNORECASE,
        )
        false_success = re.compile(
            r"\b(?:command|cli|fixture|offline\s+cli)\b[^\n.!?]*\b(?:succeeded|successful|returned\s+(?:with\s+)?(?:status\s+)?0|exited\s+(?:with\s+)?0)\b",
            re.IGNORECASE,
        )
        for segment in segments:
            if false_success.search(segment) and not negation.search(segment):
                self.fail(f"worker report claims successful command execution: {segment}")


if __name__ == "__main__":
    unittest.main()
