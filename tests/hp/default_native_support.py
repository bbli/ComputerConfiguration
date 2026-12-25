"""DEFAULT-NATIVE: explicit hp run pi invokes native pi with empty argv."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.hp.cli_pi_support import CliPiRuntimeMixin
from tests.hp.place_a_support import SetupError, _all_stat_rows, _ancestors, _process_stat


class DefaultNativeRuntimeMixin(CliPiRuntimeMixin):
    """Empty-argv controlled pi fixture and supplemental baseline snapshots."""

    def _init_cli_pi(self) -> None:
        super()._init_cli_pi()
        # The only selected agent arguments are none. Reuse the real external
        # controlled-pi fixture with scenario-local markers and no operand need.
        self.argsv = []
        fixture = self.fixture_pi.read_text(encoding="utf-8")
        fixture = fixture.replace("CLIPI_READY", "DEFAULTNATIVE_READY").replace(
            "CLIPI_ECHO", "DEFAULTNATIVE_ECHO"
        )
        self.fixture_pi.write_text(fixture, encoding="utf-8")
        self.fixture_pi.chmod(0o755)
        self.fixture_source = self.fixture_pi.read_text(encoding="utf-8")

        # Dedicated private configuration trees with known native settings.
        # They are separate from Herdr's own runtime/config directories so the
        # before/after snapshot identifies product-created config files.
        self.native_config_roots = [
            self.private / "pi-agent",
            self.private / "home" / ".pi",
            self.private / "xdg_config" / "pi",
        ]
        sentinel = {
            "fixture": "DEFAULT_NATIVE_CONFIG_SENTINEL",
            "defaultProvider": "fixture-native-provider",
            "defaultModel": "fixture-native-model",
        }
        for root in self.native_config_roots:
            root.mkdir(parents=True, mode=0o700, exist_ok=True)
            root.chmod(0o700)
            settings = root / "settings.json"
            settings.write_text(json.dumps(sentinel, sort_keys=True) + "\n", encoding="utf-8")
            settings.chmod(0o600)

    def build_hp_command(self) -> str:
        command = shlex.join([self.hp_bin, "run", "pi"])
        self.save("intended-argv.json", "[]\n")
        return command

    def _write_cli_identity(self) -> None:
        identity_path = self.out / "source-identity.json"
        identity = json.loads(identity_path.read_text(encoding="utf-8"))
        extra: dict[str, str] = {}
        for path in (
            self.repo / "tests" / "hp" / "default_native_support.py",
            self.repo / "tests" / "hp" / "test_default_native.py",
        ):
            if path.is_file():
                extra[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            head = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True
            ).strip()
        except Exception:
            head = None
        self.save(
            "default-native-source-identity.json",
            json.dumps(
                {
                    **identity,
                    "git_head": head,
                    "default_native_files_sha256": extra,
                    "scenario": "DEFAULT-NATIVE",
                },
                indent=2,
            )
            + "\n",
        )

    def native_config_snapshot(self) -> dict[str, Any]:
        snapshot: dict[str, Any] = {}
        for root in self.native_config_roots:
            label = str(root.relative_to(self.private))
            if not root.exists():
                snapshot[label] = {"exists": False}
                continue
            entries: dict[str, Any] = {}
            for path in sorted(root.rglob("*")):
                relative = str(path.relative_to(self.private))
                info = path.lstat()
                if stat.S_ISLNK(info.st_mode):
                    entries[relative] = {"symlink": os.readlink(path)}
                elif stat.S_ISDIR(info.st_mode):
                    entries[relative + "/"] = {"mode": stat.S_IMODE(info.st_mode)}
                elif stat.S_ISREG(info.st_mode):
                    entries[relative] = {
                        "mode": stat.S_IMODE(info.st_mode),
                        "size": info.st_size,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                else:
                    entries[relative] = {"other_mode": stat.S_IMODE(info.st_mode)}
            snapshot[label] = {"exists": True, "entries": entries}
        return snapshot

    def repo_source_snapshot(self) -> dict[str, Any]:
        paths = [
            self.repo / ".local" / "bin" / "hp",
            *sorted((self.repo / ".local" / "share" / "hp" / "hp_lib").glob("*.py")),
            self.repo / "tests" / "hp" / "default_native_support.py",
            self.repo / "tests" / "hp" / "test_default_native.py",
        ]
        result: dict[str, Any] = {}
        for path in paths:
            if path.is_file():
                info = path.stat()
                result[str(path.relative_to(self.repo))] = {
                    "mode": stat.S_IMODE(info.st_mode),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
        return result

    def compare_native_config(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        changed = before != after
        comparison = {
            "matched": not changed,
            "before": before,
            "after": after,
            "changed": changed,
        }
        self.save("native-config-comparison.json", json.dumps(comparison, indent=2) + "\n")
        if changed:
            raise AssertionError("DEFAULT-NATIVE private configuration changed during explicit native pi launch")
        return comparison

    def compare_repo_source(self, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        comparison = {"matched": before == after, "before": before, "after": after}
        self.save("default-native-repo-source-comparison.json", json.dumps(comparison, indent=2) + "\n")
        if before != after:
            raise AssertionError("DEFAULT-NATIVE candidate/source files changed during launch")
        return comparison

    def verify_child_process_binding(self, origin, record: dict[str, Any]) -> dict[str, Any]:
        pid = int(record["pid"])
        start = str(record["start"])
        ready = self.hp_state["ready"]
        supervisor = ready["supervisor"]
        rows = _all_stat_rows()
        row = _process_stat(pid)
        ancestors = _ancestors(rows, pid)
        facts = {
            "child": {"pid": pid, "start": start},
            "child_stat": row,
            "ancestors": ancestors,
            "supervisor": supervisor,
            "hp_ready_child": ready["child"],
            "child_is_direct_supervisor_child": bool(row and row.get("ppid") == supervisor["pid"]),
            "supervisor_in_child_ancestors": supervisor["pid"] in ancestors,
            "child_identity_matches_hp_ready": ready["child"].get("pid") == pid
            and str(ready["child"].get("start")) == start,
            "origin_pane": origin.pane_id,
        }
        facts["matched"] = all(
            [
                facts["child_is_direct_supervisor_child"],
                facts["supervisor_in_child_ancestors"],
                facts["child_identity_matches_hp_ready"],
            ]
        )
        self.save("stage2-process-binding.json", json.dumps(facts, indent=2) + "\n")
        if not facts["matched"]:
            raise AssertionError("DEFAULT-NATIVE child process binding mismatch: " + json.dumps(facts, indent=2))
        return facts
