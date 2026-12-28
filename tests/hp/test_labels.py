"""Fast display-label tests; integration scenarios exercise real Herdr separately."""
import contextlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".local/share/hp"))

from hp_lib import cli, reconcile
from hp_lib.labels import backing_tab_label


class TestBackingTabLabel(unittest.TestCase):
    def test_full_labels_are_surrounded_by_brackets(self):
        cases = {
            "ComputerConfiguration": "[ComputerConfiguration]",
            "abcdefghij": "[abcdefghij]",
            "abcdefghijklmn": "[abcdefghijklmn]",
            "abcdefghijklmno": "[abcdefghijklmno]",
            "Review": "[Review]",
            "Editor": "[Editor]",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(backing_tab_label(title), expected)

    def test_empty_and_short_labels_are_surrounded_by_brackets(self):
        cases = [("", "[]"), ("A", "[A]"), ("AB", "[AB]"), ("Logs", "[Logs]")]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(backing_tab_label(title), expected)

    def test_unicode_labels_are_preserved(self):
        cases = [
            ("αβγδεζηθικ", "[αβγδεζηθικ]"),
            ("猫犬鳥魚馬牛羊豚鹿熊", "[猫犬鳥魚馬牛羊豚鹿熊]"),
            ("🚀abcdefghi🌙", "[🚀abcdefghi🌙]"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(backing_tab_label(title), expected)

    def test_labels_with_existing_markers_or_suffixes_are_not_special(self):
        self.assertEqual(backing_tab_label("User-Agents"), "[User-Agents]")
        self.assertEqual(backing_tab_label("ab...xyz"), "[ab...xyz]")
        self.assertEqual(backing_tab_label("[Review]"), "[[Review]]")

    def test_repeated_calls_do_not_change_original_title(self):
        title = "ComputerConfiguration"
        self.assertEqual(backing_tab_label(title), "[ComputerConfiguration]")
        self.assertEqual(backing_tab_label(title), "[ComputerConfiguration]")
        self.assertEqual(title, "ComputerConfiguration")


class TestLabelCallsites(unittest.TestCase):
    def test_launch_publishes_bracketed_label_without_changing_origin_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            run = {
                "id": "run", "name": "hp-1", "origin_tab_id": "origin",
                "workspace_id": "workspace", "cwd": directory, "command": ["supervisor"],
            }
            pane = {"pane_id": "pane", "tab_id": "backing", "terminal_id": "terminal"}
            api = Mock()
            api.call.return_value = {"layout": {"root": {"pane_id": "pane"}}}
            api.pane.return_value = pane
            store = Mock(path=path)
            store.lock.side_effect = contextlib.nullcontext
            store.run_path.return_value = path

            def read_state(filename, default=None):
                return {"ready": True} if filename.name == "ready.json" else ({} if filename.name == "associations.json" else default)

            with patch.object(cli, "allocate_run", return_value=run), patch.object(
                cli, "read_json", side_effect=read_state
            ):
                result = cli.launch_run(store, {"api": api, "origin_label": "ComputerConfiguration"}, {})
            self.assertIs(result, run)
            api.call.assert_called_once_with(
                "layout.apply", workspace_id="workspace", tab_label="[ComputerConfiguration]", focus=False,
                root={"type": "pane", "command": ["supervisor"], "cwd": directory, "label": "hp-1"},
            )
            self.assertEqual(run["origin_tab_id"], "origin")

    def test_reconcile_renames_only_owned_tab_using_current_origin_label(self):
        api = Mock()
        api.tabs.return_value = [
            {"tab_id": "origin", "label": "Review"},
            {"tab_id": "unrelated", "label": "[Review]"},
            {"tab_id": "backing", "label": "[ComputerConfiguration]"},
        ]
        store = Mock()
        store.lock.side_effect = contextlib.nullcontext
        owned = {"origin": {"tab_id": "backing", "workspace_id": "workspace"}}
        with patch.object(reconcile, "owned_backings", return_value=owned):
            reconcile.reconcile_tabs(store, api)
        api.call.assert_called_once_with("tab.rename", tab_id="backing", label="[Review]")
        store.healthy.assert_called_once_with("reconcile")

    def test_reconcile_corrects_manual_backing_rename_but_skips_correct_label(self):
        for current_label in ["Custom", "R...w", "[Review]"]:
            with self.subTest(current_label=current_label):
                api = Mock()
                api.tabs.return_value = [
                    {"tab_id": "origin", "label": "Review"},
                    {"tab_id": "backing", "label": current_label},
                ]
                store = Mock()
                store.lock.side_effect = contextlib.nullcontext
                owned = {"origin": {"tab_id": "backing", "workspace_id": "workspace"}}
                with patch.object(reconcile, "owned_backings", return_value=owned):
                    reconcile.reconcile_tabs(store, api)
                if current_label == "[Review]":
                    api.call.assert_not_called()
                else:
                    api.call.assert_called_once_with("tab.rename", tab_id="backing", label="[Review]")
