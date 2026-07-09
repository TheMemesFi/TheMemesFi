#!/usr/bin/env python3
"""Validate the exact, clean Foundry submodules recorded in the release lock."""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


COMMIT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
REQUIRED_FIELDS = ("name", "repository", "commit", "localPath")


class ValidationError(Exception):
    """Raised when dependency metadata cannot be trusted."""


def run_git(
    arguments: Sequence[str], cwd: Path, allowed_returncodes: Tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git"] + list(arguments),
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode not in allowed_returncodes:
        detail = result.stderr.strip() or result.stdout.strip() or "git command failed"
        raise ValidationError(detail)
    return result


def repository_root() -> Path:
    output = run_git(("rev-parse", "--show-toplevel"), Path.cwd()).stdout.strip()
    return Path(output).resolve()


def load_manifest(lock_path: Path) -> List[Dict[str, str]]:
    if not lock_path.is_file():
        raise ValidationError("dependency lock file is missing: {}".format(lock_path))
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValidationError("dependency lock is not valid JSON: {}".format(exc))

    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValidationError("dependency lock must be an object with version 1")
    dependencies = payload.get("dependencies")
    if not isinstance(dependencies, list) or not dependencies:
        raise ValidationError("dependency lock must contain a non-empty dependencies list")
    return dependencies


def read_submodules(repo_root: Path) -> Dict[str, Dict[str, str]]:
    gitmodules = repo_root / ".gitmodules"
    if not gitmodules.is_file():
        raise ValidationError(".gitmodules is missing")

    paths_result = run_git(
        (
            "config",
            "-f",
            str(gitmodules),
            "--get-regexp",
            r"^submodule\..*\.path$",
        ),
        repo_root,
        allowed_returncodes=(0, 1),
    )
    submodules: Dict[str, Dict[str, str]] = {}
    for line in paths_result.stdout.splitlines():
        key, path = line.split(None, 1)
        section = key[: -len(".path")]
        name = section[len("submodule.") :]
        url = run_git(
            ("config", "-f", str(gitmodules), "--get", "{}.url".format(section)),
            repo_root,
        ).stdout.strip()
        submodules[path] = {"name": name, "repository": url}

    branch_result = run_git(
        (
            "config",
            "-f",
            str(gitmodules),
            "--get-regexp",
            r"^submodule\..*\.branch$",
        ),
        repo_root,
        allowed_returncodes=(0, 1),
    )
    if branch_result.returncode == 0:
        raise ValidationError("floating submodule branch configuration is forbidden")
    return submodules


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def read_index_gitlinks(repo_root: Path, dependency_root: Path) -> set:
    dependency_root_relative = dependency_root.relative_to(repo_root).as_posix()
    result = run_git(
        ("ls-files", "--stage", "-z", "--", dependency_root_relative), repo_root
    )
    gitlinks = set()
    for record in result.stdout.split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        if metadata.split(None, 1)[0] == "160000":
            gitlinks.add(path)
    return gitlinks


def find_embedded_checkouts(
    repo_root: Path, dependency_root: Path, allowed_checkout_roots: Optional[set] = None
) -> set:
    checkouts = set()
    if not dependency_root.is_dir():
        return checkouts
    allowed_checkout_paths = {
        repo_root / relative_path for relative_path in (allowed_checkout_roots or set())
    }

    def fail_walk(error: OSError) -> None:
        location = error.filename or str(dependency_root)
        detail = error.strerror or str(error)
        raise ValidationError(
            "cannot traverse dependency root at {}: {}".format(location, detail)
        )

    def reject_symlink(child: Path, entry_kind: str) -> None:
        try:
            child_mode = child.lstat().st_mode
        except OSError as exc:
            location = exc.filename or str(child)
            detail = exc.strerror or str(exc)
            raise ValidationError(
                "cannot inspect dependency entry at {}: {}".format(location, detail)
            )
        if stat.S_ISLNK(child_mode):
            raise ValidationError(
                "symlinked {} under dependency root is forbidden: {}".format(
                    entry_kind, child.relative_to(repo_root).as_posix()
                )
            )

    try:
        for current, directory_names, file_names in os.walk(
            str(dependency_root), followlinks=False, onerror=fail_walk
        ):
            current_path = Path(current)
            for directory_name in directory_names:
                reject_symlink(current_path / directory_name, "directory")
            for file_name in file_names:
                reject_symlink(current_path / file_name, "file entry")

            if ".git" in directory_names or ".git" in file_names:
                nested_in_allowed_checkout = any(
                    current_path != allowed_path
                    and is_within(current_path, allowed_path)
                    for allowed_path in allowed_checkout_paths
                )
                if not nested_in_allowed_checkout:
                    checkouts.add(current_path.relative_to(repo_root).as_posix())
                if ".git" in directory_names:
                    directory_names.remove(".git")
    except ValidationError:
        raise
    except OSError as exc:
        fail_walk(exc)
    return checkouts


def require_exact_paths(kind: str, actual_paths: set, locked_paths: set) -> None:
    unlocked = sorted(actual_paths - locked_paths)
    if unlocked:
        raise ValidationError(
            "{} under dependency root are not locked: {}".format(
                kind, ", ".join(unlocked)
            )
        )
    missing = sorted(locked_paths - actual_paths)
    if missing:
        raise ValidationError(
            "locked dependencies are not {}: {}".format(kind, ", ".join(missing))
        )


def validate_license(repo_root: Path) -> None:
    license_path = repo_root / "LICENSE"
    if not license_path.is_file():
        raise ValidationError("MIT license is missing: {}".format(license_path))
    try:
        license_text = license_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError("MIT license cannot be read: {}".format(exc))
    if "MIT License" not in license_text:
        raise ValidationError("LICENSE does not identify the MIT license")


def validate_manifest_entry(
    raw_entry: object,
    repo_root: Path,
    dependency_root: Path,
    submodules: Dict[str, Dict[str, str]],
    seen_names: set,
    seen_paths: set,
) -> str:
    if not isinstance(raw_entry, dict):
        raise ValidationError("each dependency must be an object")
    missing_fields = [field for field in REQUIRED_FIELDS if not raw_entry.get(field)]
    if missing_fields:
        raise ValidationError(
            "dependency entry is missing fields: {}".format(", ".join(missing_fields))
        )

    name = raw_entry["name"]
    repository = raw_entry["repository"]
    commit = raw_entry["commit"]
    local_path = raw_entry["localPath"]
    if not all(isinstance(value, str) for value in (name, repository, commit, local_path)):
        raise ValidationError("dependency fields must all be strings")
    if name in seen_names:
        raise ValidationError("duplicate dependency name: {}".format(name))
    if local_path in seen_paths:
        raise ValidationError("duplicate dependency localPath: {}".format(local_path))
    seen_names.add(name)
    seen_paths.add(local_path)

    if not COMMIT_RE.fullmatch(commit):
        raise ValidationError(
            "{} commit must be a 40-character hexadecimal revision".format(name)
        )
    if Path(local_path).is_absolute():
        raise ValidationError("{} localPath must be repository-relative".format(name))

    checkout = (repo_root / local_path).resolve()
    if not is_within(checkout, dependency_root):
        raise ValidationError("{} localPath escapes dependency root".format(name))
    if local_path not in submodules:
        raise ValidationError("{} is not declared as a Git submodule".format(local_path))
    if submodules[local_path]["repository"] != repository:
        raise ValidationError("{} repository does not match .gitmodules".format(name))
    if not checkout.is_dir() or not (checkout / ".git").exists():
        raise ValidationError("{} submodule checkout is missing".format(name))

    gitlink = run_git(
        ("ls-files", "--stage", "--", local_path), repo_root
    ).stdout.strip()
    gitlink_fields = gitlink.split(None, 3)
    if len(gitlink_fields) < 4 or gitlink_fields[0] != "160000":
        raise ValidationError("{} is not recorded as a Git gitlink".format(name))
    if gitlink_fields[1].lower() != commit.lower():
        raise ValidationError(
            "{} gitlink is {}, expected {}".format(
                name, gitlink_fields[1].lower(), commit.lower()
            )
        )

    head = run_git(("-C", str(checkout), "rev-parse", "HEAD"), repo_root).stdout.strip()
    if head.lower() != commit.lower():
        raise ValidationError(
            "{} checkout is {}, expected {}".format(name, head, commit.lower())
        )
    dirty = run_git(
        (
            "-C",
            str(checkout),
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignore-submodules=none",
        ),
        repo_root,
    ).stdout.strip()
    if dirty:
        raise ValidationError("{} dependency checkout is dirty".format(name))
    return local_path


def validate(lock_path: Path, dependency_root_arg: Path) -> int:
    repo_root = repository_root()
    dependency_root = (
        dependency_root_arg
        if dependency_root_arg.is_absolute()
        else repo_root / dependency_root_arg
    ).resolve()
    if not is_within(dependency_root, repo_root):
        raise ValidationError("dependency root must be inside the repository")

    dependencies = load_manifest(lock_path)
    validate_license(repo_root)
    submodules = read_submodules(repo_root)
    seen_names = set()
    seen_paths = set()
    locked_paths = {
        validate_manifest_entry(
            entry,
            repo_root,
            dependency_root,
            submodules,
            seen_names,
            seen_paths,
        )
        for entry in dependencies
    }
    dependency_submodules = {
        path
        for path in submodules
        if is_within((repo_root / path).resolve(), dependency_root)
    }
    dependency_gitlinks = read_index_gitlinks(repo_root, dependency_root)
    dependency_checkouts = find_embedded_checkouts(
        repo_root, dependency_root, locked_paths
    )
    require_exact_paths("submodules", dependency_submodules, locked_paths)
    require_exact_paths("gitlinks", dependency_gitlinks, locked_paths)
    require_exact_paths("checkouts", dependency_checkouts, locked_paths)

    print("validated {} pinned dependencies".format(len(dependencies)))
    return 0


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    lock_path = args.lock if args.lock.is_absolute() else Path.cwd() / args.lock
    try:
        return validate(lock_path.resolve(), args.root)
    except ValidationError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
