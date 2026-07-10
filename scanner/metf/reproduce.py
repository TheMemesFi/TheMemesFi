"""Pure construction of the portable admission reproduction command."""

from __future__ import annotations

from pathlib import Path
import shlex


def _safe_relative(value: str, label: str) -> str:
    path = Path(value)
    if not value or path.is_absolute() or ".." in path.parts:
        raise ValueError("{} must be a safe repository-relative path".format(label))
    return path.as_posix()


def evidence_output_relative(
    repo_root: Path, evidence_root: Path, chain_id: int, block_number: int
) -> str:
    try:
        return evidence_root.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return "scanner/evidence/reproduce-{}-{}".format(chain_id, block_number)


def build_reproduce_command(
    *,
    evidence_commit: str,
    chain_id: int,
    block_number: int,
    input_relative: str,
    output_relative: str,
    rpc_url: str,
    scanner_version: str,
    python_version: str,
    python_implementation: str,
) -> str:
    input_relative = _safe_relative(input_relative, "input path")
    output_relative = _safe_relative(output_relative, "output path")

    def repo_path(relative: str) -> str:
        return '"$repo"/{}'.format(shlex.quote(_safe_relative(relative, "repo path")))

    python_version_probe = shlex.join(
        ["python3", "-c", "import platform; print(platform.python_version())"]
    )
    python_implementation_probe = shlex.join(
        [
            "python3",
            "-c",
            "import platform; print(platform.python_implementation())",
        ]
    )
    scanner_version_probe = shlex.join(
        [
            "python3",
            "-c",
            "from scanner.metf.version import SCANNER_VERSION; print(SCANNER_VERSION)",
        ]
    )
    command = " ".join(
        (
            "python3",
            repo_path("scanner/scan.py"),
            "admission",
            "--chain",
            str(chain_id),
            "--block",
            str(block_number),
            "--tokens",
            repo_path(input_relative),
            "--out",
            repo_path(output_relative),
            "--rpc-url",
            shlex.quote(rpc_url),
        )
    )
    return (
        'repo="$(git rev-parse --show-toplevel)" && '
        'test "$(git -C "$repo" rev-parse HEAD)" = {} && '.format(
            shlex.quote(evidence_commit)
        )
        + 'test -z "$(git -C "$repo" status --porcelain=v1 --untracked-files=all)" && '
        + 'test "$({})" = {} && '.format(
            python_version_probe, shlex.quote(python_version)
        )
        + 'test "$({})" = {} && '.format(
            python_implementation_probe, shlex.quote(python_implementation)
        )
        + 'test "$(PYTHONPATH="$repo" {})" = {} && '.format(
            scanner_version_probe, shlex.quote(scanner_version)
        )
        + "env PYTHONHASHSEED=0 {}".format(command)
    )
