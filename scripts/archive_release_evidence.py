#!/usr/bin/env python3
"""Stage one verified release run as Source-A evidence for commit B.

The command verifies the original clean Source-A manifest first, then copies
every runtime-evidence blob byte-for-byte below
`release/evidence/<chainId>/<A>/release-run/`.  It never commits or pushes.
After review, a human creates the evidence-only commit B and regenerates the
external release manifest against clean B using the same logs package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional, Sequence

from validate_manifest import ManifestError, _load_json, validate_manifest


ROOT = Path(__file__).resolve().parent.parent


class ArchiveError(ValueError):
    pass


def _relative(value: Any) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ArchiveError("runtime evidence path is not canonical")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ArchiveError("runtime evidence path is not canonical")
    return path.as_posix()


def archive_release_evidence(
    *,
    root: Path,
    manifest_path: Path,
    logs_root: Path,
    chain_id: int,
) -> Path:
    root = root.resolve()
    manifest_path = manifest_path.resolve()
    logs_root = logs_root.resolve()
    manifest = _load_json(manifest_path, "source release manifest")
    if not isinstance(manifest, Mapping):
        raise ArchiveError("source release manifest is not an object")
    try:
        validate_manifest(
            manifest,
            root,
            root / "release" / "manifest.schema.json",
            logs_root,
        )
    except (ManifestError, OSError, ValueError) as exc:
        raise ArchiveError("source release manifest is not fully valid: {}".format(exc)) from exc
    source = str(manifest.get("subject", {}).get("commit"))
    destination = root / "release" / "evidence" / str(chain_id) / source / "release-run"
    if destination.exists():
        raise ArchiveError("release-run evidence destination already exists")
    run_evidence = manifest.get("runEvidence")
    if not isinstance(run_evidence, list) or not run_evidence:
        raise ArchiveError("release runtime evidence inventory is empty")
    for raw in run_evidence:
        if not isinstance(raw, Mapping) or set(raw) != {"path", "sha256"}:
            raise ArchiveError("runtime evidence binding is not closed")
        relative = _relative(raw.get("path"))
        source_path = logs_root / relative
        target_path = destination / relative
        if source_path.is_symlink() or not source_path.is_file():
            raise ArchiveError("runtime evidence source is missing: {}".format(relative))
        payload = source_path.read_bytes()
        if hashlib.sha256(payload).hexdigest() != raw.get("sha256"):
            raise ArchiveError("runtime evidence source hash mismatch: {}".format(relative))
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if target_path.exists() or target_path.is_symlink():
            raise ArchiveError("runtime evidence target already exists: {}".format(relative))
        target_path.write_bytes(payload)
    return destination


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--logs-root", type=Path, required=True)
    parser.add_argument("--chain-id", type=int, choices=(4663, 46630), required=True)
    args = parser.parse_args(argv)
    try:
        destination = archive_release_evidence(
            root=args.root,
            manifest_path=args.manifest,
            logs_root=args.logs_root,
            chain_id=args.chain_id,
        )
    except (ArchiveError, OSError, ValueError, json.JSONDecodeError) as exc:
        print("release evidence archive failed: {}".format(exc))
        return 1
    print("release evidence staged for evidence-only commit: {}".format(destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
