#!/usr/bin/env python3
"""Thin CASE_DRIVER adapter for the unchanged retained unsafe-isolate driver.

The selected runner supplies CAPTURE_DIR and REPOSITORY_ROOT in the environment,
while the retained driver requires them as literal --capture/--repository
arguments. This adapter only forwards those runner-owned bindings, runs the
exact retained driver once, and publishes a stable absolute path to that
attempt's fresh capture-map.json for the runner's retained-validator step.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

def main() -> int:
    capture = Path(os.environ["CAPTURE_DIR"]).resolve()
    repository = Path(os.environ["REPOSITORY_ROOT"]).resolve()
    retained = repository / "tests" / "hp" / "origin_unsafe_isolate_driver.py"
    cp = subprocess.run(
        [sys.executable, str(retained), "--capture", str(capture), "--repository", str(repository)],
        cwd=str(repository), env=os.environ.copy(),
    )
    fresh_map = capture / "capture-map.json"
    map_binding = os.environ.get("HP_CASE_CAPTURE_MAP_LINK")
    if map_binding and fresh_map.is_file():
        link = Path(map_binding)
        if not link.is_absolute():
            raise ValueError("HP_CASE_CAPTURE_MAP_LINK must be absolute")
        if link.is_symlink() or link.exists():
            link.unlink()
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(fresh_map)
    return cp.returncode


if __name__ == "__main__":
    raise SystemExit(main())
