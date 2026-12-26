"""Read-only evidence test for confirmed case I1-READY.

The Herdr/Neovim worker produces fresh captures under CAPTURE_DIR following
the selected Markdown runner. This test never launches or controls Herdr,
tmux or Neovim; it only inspects those captures after the attempt.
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
        "to the retained I1-READY evidence directory"
    )


def _files(root: Path) -> list[tuple[Path, str]]:
    result = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            result.append((path, path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return result


def _is_log_or_report(path: Path) -> bool:
    name = path.name.lower()
    return (
        name == "procedure.log"
        or name.startswith("herdr-")
        or name.endswith(".stderr")
        or "report" in name
    )


def _json_docs(items: list[tuple[Path, str]]) -> list[tuple[Path, object]]:
    docs: list[tuple[Path, object]] = []
    for path, text in items:
        if _is_log_or_report(path):
            continue
        candidate = text.strip()
        if not candidate or not candidate.startswith(("{", "[")):
            continue
        try:
            docs.append((path, json.loads(candidate)))
        except (ValueError, TypeError):
            for line in candidate.splitlines():
                line = line.strip()
                if not line.startswith(("{", "[")):
                    continue
                try:
                    docs.append((path, json.loads(line)))
                except (ValueError, TypeError):
                    continue
    return docs


def _walk(value: object):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _all_dicts(docs: list[tuple[Path, object]]) -> list[tuple[Path, dict]]:
    found = []
    for path, doc in docs:
        for node in _walk(doc):
            found.append((path, node))
    return found


def _result_dict(doc: object) -> dict | None:
    if isinstance(doc, dict) and isinstance(doc.get("result"), dict):
        return doc["result"]
    return None


def _strip_ansi(text: str) -> str:
    text = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    return text.replace("\r", "")


def _screen_candidates(items: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    result = []
    for path, text in items:
        if _is_log_or_report(path) or path.suffix.lower() in {".json", ".jsonl"}:
            continue
        result.append((path, _strip_ansi(text)))
    return result


def _creation(items, expected_label=None, expected_tab_label=None):
    for path, doc in _json_docs(items):
        result = _result_dict(doc)
        if not result:
            continue
        workspace = result.get("workspace")
        tab = result.get("tab")
        pane = result.get("root_pane")
        if not (isinstance(workspace, dict) and isinstance(tab, dict) and isinstance(pane, dict)):
            continue
        ids = [
            workspace.get("workspace_id"),
            tab.get("tab_id"),
            pane.get("pane_id"),
            pane.get("terminal_id"),
        ]
        if not all(isinstance(item, str) and item for item in ids):
            continue
        if expected_label:
            joined = json.dumps(doc, ensure_ascii=False)
            if expected_label not in joined:
                continue
        if expected_tab_label:
            joined = json.dumps(doc, ensure_ascii=False)
            if expected_tab_label not in joined:
                continue
        return path, workspace, tab, pane
    return None


class TestI1Ready(unittest.TestCase):
    def test_real_origin_terminal_readiness(self):
        root = _capture_dir()
        items = _files(root)
        self.assertTrue(items, f"no retained capture files under {root}")
        docs = _json_docs(items)
        dicts = _all_dicts(docs)

        expected_label = os.environ.get("HERDR_EXPECTED_WORKSPACE_LABEL") or "I1ReadyWork-20261225-01"
        expected_tab_label = os.environ.get("HERDR_EXPECTED_TAB_LABEL") or "I1ReadyOrigin-20261225-01"
        expected_cwd = os.environ.get("HERDR_EXPECTED_ORIGIN_CWD")

        created = _creation(
            items,
            expected_label if expected_label else None,
            expected_tab_label if expected_tab_label else None,
        )
        if created is None:
            created = _creation(items)
        self.assertIsNotNone(created, "no successful workspace creation response with workspace/tab/root_pane identities")
        creation_path, workspace, tab, root_pane = created
        W = workspace["workspace_id"]
        T = tab["tab_id"]
        P = root_pane["pane_id"]
        TERM = root_pane["terminal_id"]
        self.assertTrue(W and T and P and TERM)
        observed_cwd = root_pane.get("cwd") or workspace.get("cwd") or workspace.get("root_cwd")
        if observed_cwd and expected_cwd:
            self.assertEqual(os.path.realpath(observed_cwd), os.path.realpath(expected_cwd))
        self.assertTrue(str(creation_path))

        # 4.1 Named API snapshot identifies the responding server and origin membership.
        snapshot = None
        snapshot_path = None
        for path, node in dicts:
            if isinstance(node.get("result"), dict) and isinstance(node["result"].get("snapshot"), dict):
                snapshot = node["result"]["snapshot"]
                snapshot_path = path
                break
            if {"version", "protocol", "workspaces", "tabs", "panes"} <= set(node):
                snapshot = node
                snapshot_path = path
                break
        self.assertIsNotNone(snapshot, "no named API snapshot response found")
        self.assertIsInstance(snapshot.get("version"), str)
        self.assertTrue(snapshot["version"])
        self.assertIsInstance(snapshot.get("protocol"), int)
        snapshot_workspaces = snapshot.get("workspaces") or []
        snapshot_tabs = snapshot.get("tabs") or []
        snapshot_panes = snapshot.get("panes") or []
        self.assertTrue(any(isinstance(w, dict) and w.get("workspace_id") == W for w in snapshot_workspaces), "snapshot lacks retained workspace")
        self.assertTrue(any(isinstance(t, dict) and t.get("tab_id") == T for t in snapshot_tabs), "snapshot lacks retained tab")
        matching_panes = [p for p in snapshot_panes if isinstance(p, dict) and p.get("pane_id") == P]
        self.assertTrue(matching_panes, "snapshot lacks retained origin pane")
        self.assertTrue(any(p.get("terminal_id") == TERM for p in matching_panes), "snapshot pane terminal identity differs")
        self.assertTrue(str(snapshot_path))

        # 4.2 Recognizable outer Herdr viewport for this attempt.
        screens = _screen_candidates(items)
        outer_candidates = []
        for path, text in screens:
            if not text.strip():
                continue
            if (expected_label and expected_label in text) or (expected_tab_label and expected_tab_label in text):
                outer_candidates.append((path, text))
            elif re.search(r"\bherdr\b", text, re.IGNORECASE):
                outer_candidates.append((path, text))
        self.assertTrue(outer_candidates, "no nonblank outer Herdr screen capture with session/herdr chrome found")

        # 4.3 Fresh pane read-back preserves exact creation identities.
        pane_get_matches = []
        for path, node in dicts:
            result = _result_dict(node)
            if not result or not isinstance(result.get("pane"), dict):
                continue
            pane = result["pane"]
            if (
                pane.get("pane_id") == P
                and pane.get("terminal_id") == TERM
                and pane.get("workspace_id") == W
                and pane.get("tab_id") == T
            ):
                pane_get_matches.append((path, pane))
        self.assertTrue(pane_get_matches, "no fresh pane get read-back preserves W/T/P/terminal identity")
        # Freshness: not merely the creation response itself.
        self.assertTrue(any(path != creation_path for path, _ in pane_get_matches))

        # 4.4 Fresh process facts identify selected real Neovim.
        process_records = []
        for path, node in dicts:
            result = _result_dict(node)
            info = result.get("process_info") if result else None
            if isinstance(info, dict) and info.get("pane_id") == P:
                process_records.append((path, info))
        self.assertTrue(process_records, "no fresh pane process-info for retained origin pane")
        matched_process = False
        for _, info in process_records:
            for proc in info.get("foreground_processes") or []:
                if not isinstance(proc, dict):
                    continue
                names = [proc.get("name"), proc.get("argv0"), proc.get("cmdline")]
                argv = proc.get("argv") if isinstance(proc.get("argv"), list) else []
                names.extend(argv[:1])
                if not any(isinstance(v, str) and (v == "nvim" or os.path.basename(v) == "nvim" or "nvim" in os.path.basename(v)) for v in names):
                    continue
                if argv:
                    clean_argv = [str(x) for x in argv]
                    # The expected launch option sequence must occur in order.
                    idx = 0
                    for expected_arg in ("--clean", "-c", "terminal", "-c", "startinsert"):
                        while idx < len(clean_argv) and clean_argv[idx] != expected_arg:
                            idx += 1
                        self.assertLess(idx, len(clean_argv), f"process argv lacks ordered launch option {expected_arg!r}: {clean_argv}")
                        idx += 1
                matched_process = True
                break
            if matched_process:
                break
        self.assertTrue(matched_process, "no foreground Neovim process facts in retained origin pane")

        # 4.5 Complete rendered terminal view plus clean Neovim Terminal-mode indicator.
        terminal_views = []
        for path, text in screens:
            lines = [line.strip() for line in text.splitlines()]
            if not any("-- TERMINAL --" in line for line in lines):
                continue
            meaningful = [
                line for line in lines
                if line and "-- TERMINAL --" not in line and re.search(r"[A-Za-z0-9]{2,}", line)
            ]
            if meaningful:
                terminal_views.append((path, text))
        self.assertTrue(
            terminal_views,
            "no fresh rendered terminal capture shows both embedded terminal contents and -- TERMINAL --",
        )


if __name__ == "__main__":
    unittest.main()
