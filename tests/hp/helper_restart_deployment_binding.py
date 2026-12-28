#!/usr/bin/env python3
"""Read-only comparison of deployed updated hp files with current candidate files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files_for(root: Path) -> dict[str, dict]:
    paths = [root / ".local/bin/hp", *sorted((root / ".local/share/hp/hp_lib").glob("*.py"))]
    result = {}
    for path in sorted(paths):
        if not path.is_file():
            raise SystemExit(f"missing candidate file: {path}")
        rel = path.relative_to(root).as_posix()
        result[rel] = {"sha256": sha256(path), "mode": oct(path.stat().st_mode & 0o777)}
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("repository", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.repository.is_absolute() or not args.deployment.is_absolute() or not args.output.is_absolute():
        parser.error("repository, deployment and output must be absolute")
    current = files_for(args.repository.resolve())
    deployed = files_for(args.deployment.resolve())
    value = {
        "repository": str(args.repository.resolve()),
        "deployment": str(args.deployment.resolve()),
        "current": current,
        "deployed": deployed,
        "matches": current == deployed,
    }
    args.output.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
