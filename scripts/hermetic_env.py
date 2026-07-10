#!/usr/bin/env python3
"""Closed subprocess environments for release- and receipt-critical commands.

The parent process contributes only its executable search path and the minimum
Windows process baseline.  User homes and user-level Git, npm, GPG and XDG
configuration are deliberately replaced with a fresh process-private root.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import threading
from typing import Dict, Mapping, Optional, Sequence, Tuple


INHERITED_ENVIRONMENT_KEYS = {
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
}

RESERVED_ENVIRONMENT_KEYS = {
    "COREPACK_HOME",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_CONFIG_SYSTEM",
    "GIT_OPTIONAL_LOCKS",
    "GIT_TERMINAL_PROMPT",
    "GNUPGHOME",
    "HOME",
    "NPM_CONFIG_CACHE",
    "NPM_CONFIG_FUND",
    "NPM_CONFIG_GLOBALCONFIG",
    "NPM_CONFIG_PREFIX",
    "NPM_CONFIG_UPDATE_NOTIFIER",
    "NPM_CONFIG_USERCONFIG",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
}


class HermeticEnvironmentError(ValueError):
    """Raised when a closed environment or executable binding is invalid."""


_ROOT_LOCK = threading.Lock()
_PROCESS_ROOT: Optional[tempfile.TemporaryDirectory[str]] = None


def _process_root() -> Path:
    """Return one fresh private root for the lifetime of this Python process."""

    global _PROCESS_ROOT
    with _ROOT_LOCK:
        if _PROCESS_ROOT is None:
            _PROCESS_ROOT = tempfile.TemporaryDirectory(prefix="metf-hermetic-")
            root = Path(_PROCESS_ROOT.name)
            root.chmod(0o700)
            for relative in (
                "cache",
                "config",
                "data",
                "gnupg",
                "npm-cache",
                "npm-prefix",
                "corepack",
            ):
                directory = root / relative
                directory.mkdir(mode=0o700)
            for filename in ("npm-userconfig", "npm-globalconfig"):
                config = root / filename
                config.touch(mode=0o600)
                config.chmod(0o600)
        return Path(_PROCESS_ROOT.name)


def validate_executable(path: Path, label: str = "executable") -> Path:
    """Resolve and require a real executable file without invoking a shell."""

    try:
        resolved = path.expanduser().resolve(strict=True)
    except OSError as exc:
        raise HermeticEnvironmentError("{} is unavailable".format(label)) from exc
    if not resolved.is_file() or not os.access(str(resolved), os.X_OK):
        raise HermeticEnvironmentError("{} is not an executable file".format(label))
    return resolved


def resolve_executable(
    name: str,
    environment: Optional[Mapping[str, str]] = None,
) -> Path:
    """Bind a command name to one absolute executable selected by the closed PATH."""

    if not name or os.path.basename(name) != name:
        raise HermeticEnvironmentError("executable name is not canonical")
    source = os.environ if environment is None else environment
    candidate = shutil.which(name, path=source.get("PATH"))
    if candidate is None:
        raise HermeticEnvironmentError("{} executable is unavailable".format(name))
    return validate_executable(Path(candidate), name)


def bind_command(
    args: Sequence[str],
    environment: Optional[Mapping[str, str]] = None,
) -> Tuple[str, ...]:
    """Return a command whose program is bound to an absolute executable path."""

    if not args:
        raise HermeticEnvironmentError("command is empty")
    return (str(resolve_executable(args[0], environment)), *tuple(args[1:]))


def closed_environment(
    explicit: Optional[Mapping[str, str]] = None,
    inherited: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Return a deterministic baseline plus explicitly approved command inputs."""

    source = os.environ if inherited is None else inherited
    explicit_values = dict(explicit or {})
    reserved = RESERVED_ENVIRONMENT_KEYS.intersection(explicit_values)
    if reserved:
        raise HermeticEnvironmentError(
            "reserved environment keys cannot be overridden: {}".format(
                ", ".join(sorted(reserved))
            )
        )
    if any(
        not isinstance(key, str)
        or not isinstance(value, str)
        or not key
        or "\x00" in key
        or "\x00" in value
        for key, value in explicit_values.items()
    ):
        raise HermeticEnvironmentError("explicit environment entries must be nonempty strings without NUL")
    root = _process_root()
    environment = {
        key: value
        for key, value in source.items()
        if key in INHERITED_ENVIRONMENT_KEYS
    }
    environment.update(
        {
            "CI": "1",
            "COREPACK_HOME": str(root / "corepack"),
            "GIT_CONFIG_COUNT": "0",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GNUPGHOME": str(root / "gnupg"),
            "HOME": str(root),
            "LANG": "C",
            "LC_ALL": "C",
            "NO_COLOR": "1",
            "NPM_CONFIG_CACHE": str(root / "npm-cache"),
            "NPM_CONFIG_FUND": "false",
            "NPM_CONFIG_GLOBALCONFIG": str(root / "npm-globalconfig"),
            "NPM_CONFIG_PREFIX": str(root / "npm-prefix"),
            "NPM_CONFIG_UPDATE_NOTIFIER": "false",
            "NPM_CONFIG_USERCONFIG": str(root / "npm-userconfig"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "TERM": "dumb",
            "TZ": "UTC",
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
        }
    )
    environment.update(explicit_values)
    return environment
