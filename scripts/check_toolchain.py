#!/usr/bin/env python3
"""Verify the exact public-CI toolchain used by the mETF release gate."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Dict, Sequence


ROOT = Path(__file__).resolve().parent.parent
EXPECTED = {
    "python": "3.13.12",
    "node": "24.18.0",
    "npm": "11.16.0",
    "forge": "1.7.1",
    "cast": "1.7.1",
    "forgeCommit": "4072e48705af9d93e3c0f6e29e93b5e9a40caed8",
    "castCommit": "4072e48705af9d93e3c0f6e29e93b5e9a40caed8",
}


class ToolchainError(ValueError):
    pass


def _output(args: Sequence[str], cwd: Path = ROOT) -> str:
    try:
        return subprocess.run(
            args,
            cwd=str(cwd),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ToolchainError("toolchain command failed: {}".format(" ".join(args))) from exc


def observed_versions() -> Dict[str, str]:
    forge = _output(("forge", "--version"), ROOT / "contracts")
    cast = _output(("cast", "--version"), ROOT / "contracts")
    forge_version = re.search(r"^forge Version:\s*(\S+)$", forge, re.MULTILINE)
    forge_commit = re.search(r"^Commit SHA:\s*([0-9a-f]{40})$", forge, re.MULTILINE)
    cast_version = re.search(r"^cast Version:\s*(\S+)$", cast, re.MULTILINE)
    cast_commit = re.search(r"^Commit SHA:\s*([0-9a-f]{40})$", cast, re.MULTILINE)
    if forge_version is None or forge_commit is None or cast_version is None or cast_commit is None:
        raise ToolchainError("forge version output is malformed")
    python = "{}.{}.{}".format(*sys.version_info[:3])
    return {
        "python": python,
        "node": _output(("node", "--version")).removeprefix("v"),
        "npm": _output(("npm", "--version")),
        "forge": forge_version.group(1),
        "cast": cast_version.group(1),
        "forgeCommit": forge_commit.group(1),
        "castCommit": cast_commit.group(1),
    }


def validate_toolchain(observed: Dict[str, str]) -> None:
    if observed != EXPECTED:
        differences = [
            "{} expected {}, observed {}".format(key, EXPECTED[key], observed.get(key, "<missing>"))
            for key in EXPECTED
            if observed.get(key) != EXPECTED[key]
        ]
        raise ToolchainError("toolchain mismatch: " + "; ".join(differences))
    package = json.loads((ROOT / "website" / "package.json").read_text(encoding="utf-8"))
    if package.get("engines") != {"node": EXPECTED["node"], "npm": EXPECTED["npm"]}:
        raise ToolchainError("website engine policy differs from release toolchain")
    if package.get("packageManager") != "npm@{}".format(EXPECTED["npm"]):
        raise ToolchainError("website packageManager differs from release toolchain")


def main() -> int:
    try:
        observed = observed_versions()
        validate_toolchain(observed)
    except (ToolchainError, OSError, ValueError, json.JSONDecodeError) as exc:
        print("toolchain check failed: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(observed, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
