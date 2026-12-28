#!/usr/bin/env python3
"""Read-only source/test/support closure manifest for helper-restart verification."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect(root: Path) -> dict:
    paths = [
        root / ".local/bin/hp",
        root / "docs/hp.md",
        root / "tests/__init__.py",
        root / "tests/hp/__init__.py",
        root / "tests/hp/helper_restart_live_driver.py",
        root / "tests/hp/helper_restart_dead_driver.py",
        root / "tests/hp/helper_restart_proxy.py",
        root / "tests/hp/helper_restart_fixture.py",
        root / "tests/hp/helper_restart_state.py",
        root / "tests/hp/helper_restart_manifest.py",
        root / "tests/hp/helper_restart_deployment_binding.py",
        root / "tests/hp/test_helper_restart_live.py",
        root / "tests/hp/test_helper_restart_dead.py",
        root / "tests/hp/helper_restart_unsafe_driver.py",
        root / "tests/hp/test_helper_restart_unsafe.py",
        root / "tests/hp/unsafe_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_stop_incomplete_driver.py",
        root / "tests/hp/test_helper_restart_stop_incomplete.py",
        root / "tests/hp/helper_restart_stop_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_start_fail_driver.py",
        root / "tests/hp/helper_restart_start_gate/sitecustomize.py",
        root / "tests/hp/test_helper_restart_start_fail.py",
        root / "tests/hp/helper_restart_not_ready_proxy.py",
        root / "tests/hp/helper_restart_not_ready_driver.py",
        root / "tests/hp/test_helper_restart_not_ready.py",
        root / "tests/hp/helper_restart_diagnostics_driver.py",
        root / "tests/hp/test_helper_restart_diagnostics.py",
        root / "tests/hp/helper_restart_cancel_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_cancel_before_stop_driver.py",
        root / "tests/hp/test_helper_restart_cancel_before_stop.py",
        root / "tests/hp/helper_restart_cancel_after_stop_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_cancel_after_stop_driver.py",
        root / "tests/hp/test_helper_restart_cancel_after_stop.py",
        root / "tests/hp/helper_restart_cancel_after_start_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_cancel_after_start_driver.py",
        root / "tests/hp/test_helper_restart_cancel_after_start.py",
        root / "tests/hp/helper_restart_busy_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_busy_driver.py",
        root / "tests/hp/test_helper_restart_busy.py",
        root / "tests/hp/helper_restart_later_driver.py",
        root / "tests/hp/test_helper_restart_later.py",
        root / "tests/hp/helper_restart_retry_spawn_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_retry_after_failure_driver.py",
        root / "tests/hp/test_helper_restart_retry_after_failure.py",
        root / "tests/hp/helper_restart_launch_busy_driver.py",
        root / "tests/hp/test_helper_restart_launch_busy.py",
        root / "tests/hp/helper_restart_attach_busy_driver.py",
        root / "tests/hp/test_helper_restart_attach_busy.py",
        root / "tests/hp/helper_restart_acquire_gate/sitecustomize.py",
        root / "tests/hp/helper_restart_acquire_busy_driver.py",
        root / "tests/hp/test_helper_restart_acquire_busy.py",
        root / "tests/hp/helper_restart_cleanup_proxy.py",
        root / "tests/hp/helper_restart_cleanup_cleared_proxy.py",
        root / "tests/hp/helper_restart_cleanup_pending_driver.py",
        root / "tests/hp/test_helper_restart_cleanup_pending.py",
        root / "tests/hp/helper_restart_cleanup_cleared_driver.py",
        root / "tests/hp/test_helper_restart_cleanup_cleared.py",
        root / "tests/hp/place_a_support.py",
        root / "tests/hp/label_support.py",
    ]
    paths.extend(sorted((root / ".local/share/hp/hp_lib").glob("*.py")))
    old = root / "tests/hp/helper_restart_old_hp"
    paths.extend(sorted(p for p in old.rglob("*") if p.is_file()))
    files = {}
    for path in sorted(set(paths)):
        rel = path.relative_to(root).as_posix()
        if not path.is_file():
            raise SystemExit(f"missing required closure file: {rel}")
        files[rel] = {
            "sha256": sha256(path),
            "mode": oct(path.stat().st_mode & 0o777),
            "size": path.stat().st_size,
        }
    return {"root": str(root), "files": files}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.root.is_absolute() or not args.output.is_absolute():
        parser.error("root and output must be absolute")
    value = collect(args.root.resolve())
    args.output.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
