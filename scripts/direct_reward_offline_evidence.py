#!/usr/bin/env python3
"""Build and verify deterministic repository-only Direct Reward evidence.

The bundle deliberately contains no wallet secret, transaction request, receipt, live
RPC response, deployment claim, legal conclusion, or security attestation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Iterable


SCHEMA = "thememes.direct-reward-offline-evidence.v1"
MAX_FILES = 512
MAX_TOTAL_BYTES = 64 * 1024 * 1024

FIXED_ARTIFACTS = (
    Path(".github/workflows/verify.yml"),
    Path("MASTERPLAN.md"),
    Path("docs/reward-v1/ARCHITECTURE.md"),
    Path("docs/reward-v1/VERIFICATION.md"),
    Path("LAUNCH-CHECKLIST.md"),
    Path("README.md"),
    Path("AGENTS.md"),
    Path("reward-bot/package.json"),
    Path("reward-bot/package-lock.json"),
    Path("reward-bot/config/routes.mainnet.json"),
    Path("contracts/direct-rewards/foundry.toml"),
    Path("contracts/direct-rewards/src/DirectBatchPayout.sol"),
    Path("contracts/direct-rewards/out/DirectBatchPayout.sol/DirectBatchPayout.json"),
    Path("website/package.json"),
    Path("website/package-lock.json"),
)

EXCLUDED_CLAIMS = (
    "mainnet-launch",
    "mainnet-broadcast",
    "deployment",
    "live-route-admission",
    "provider-readiness",
    "operations-pass",
    "security-pass",
    "legal-pass",
)


class EvidenceError(RuntimeError):
    """Raised when an offline evidence boundary is invalid."""


def _run_git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown git failure"
        raise EvidenceError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def _canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    ).encode("utf-8")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise EvidenceError(f"unsafe bundle path: {value!r}")
    return path


def _collect_artifacts(root: Path) -> list[Path]:
    artifacts = list(FIXED_ARTIFACTS)
    website_dist = root / "website/dist"
    if not website_dist.is_dir():
        raise EvidenceError("missing built website directory: website/dist")
    for path in sorted(website_dist.rglob("*")):
        if path.is_symlink():
            raise EvidenceError(f"symlink is forbidden in evidence: {path.relative_to(root)}")
        if path.is_file():
            artifacts.append(path.relative_to(root))

    unique = sorted(set(artifacts), key=lambda path: path.as_posix())
    if len(unique) > MAX_FILES:
        raise EvidenceError(f"evidence file count exceeds {MAX_FILES}")
    if Path("website/dist/index.html") not in unique:
        raise EvidenceError("built website is missing website/dist/index.html")
    return unique


def _read_artifact(root: Path, relative: Path) -> bytes:
    source = root / relative
    if source.is_symlink() or not source.is_file():
        raise EvidenceError(f"missing regular evidence artifact: {relative.as_posix()}")
    payload = source.read_bytes()
    root_marker = str(root).encode("utf-8")
    if root_marker and root_marker in payload:
        raise EvidenceError(f"artifact contains a machine-local repository path: {relative.as_posix()}")
    return payload


def _assert_clean_source(root: Path, source_commit: str) -> tuple[str, str]:
    if re.fullmatch(r"[0-9a-f]{40,64}", source_commit) is None:
        raise EvidenceError("source commit must be a lowercase full Git object id")
    head = _run_git(root, "rev-parse", "HEAD").lower()
    if head != source_commit:
        raise EvidenceError(f"source commit does not match HEAD: expected {head}")
    status = _run_git(
        root,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if status:
        raise EvidenceError("source checkout must be clean before evidence is built")
    tree = _run_git(root, "rev-parse", "HEAD^{tree}").lower()
    return head, tree


def build_bundle(repo_root: Path, output_root: Path, source_commit: str) -> Path:
    root = repo_root.resolve()
    output = output_root.resolve()
    if not (root / ".git").exists():
        raise EvidenceError("repository root is not a Git checkout")
    if _is_within(output, root):
        raise EvidenceError("evidence output must stay outside the source repository")

    head, tree = _assert_clean_source(root, source_commit.lower())
    artifacts = _collect_artifacts(root)
    payloads: list[tuple[Path, bytes]] = []
    total_bytes = 0
    for relative in artifacts:
        payload = _read_artifact(root, relative)
        total_bytes += len(payload)
        if total_bytes > MAX_TOTAL_BYTES:
            raise EvidenceError(f"evidence payload exceeds {MAX_TOTAL_BYTES} bytes")
        payloads.append((relative, payload))

    artifact_entries = [
        {
            "bytes": len(payload),
            "path": f"artifacts/{relative.as_posix()}",
            "sha256": _sha256(payload),
            "sourcePath": relative.as_posix(),
        }
        for relative, payload in payloads
    ]
    manifest = {
        "artifacts": artifact_entries,
        "chainId": 4663,
        "schema": SCHEMA,
        "scope": {
            "excludedClaims": list(EXCLUDED_CLAIMS),
            "kind": "repository-only",
            "verifiedClaims": [
                "clean-source-commit",
                "active-artifact-integrity",
                "deterministic-bundle",
            ],
        },
        "source": {"commit": head, "tree": tree},
    }
    manifest_bytes = _canonical_json(manifest)
    bundle_hash = _sha256(manifest_bytes)

    output.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".direct-reward-evidence-", dir=output))
    try:
        for relative, payload in payloads:
            destination = temporary / "artifacts" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
        (temporary / "manifest.json").write_bytes(manifest_bytes)

        target = output / bundle_hash
        if target.exists():
            verify_bundle(target)
            shutil.rmtree(temporary)
        else:
            temporary.replace(target)
        verify_bundle(target)
        return target
    except Exception:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


def _actual_files(bundle: Path) -> Iterable[PurePosixPath]:
    for path in sorted(bundle.rglob("*")):
        if path.is_symlink():
            raise EvidenceError(f"symlink is forbidden in bundle: {path.relative_to(bundle)}")
        if path.is_file():
            yield PurePosixPath(path.relative_to(bundle).as_posix())


def verify_bundle(bundle_path: Path) -> dict[str, Any]:
    bundle = bundle_path.resolve()
    if not bundle.is_dir() or re.fullmatch(r"[0-9a-f]{64}", bundle.name) is None:
        raise EvidenceError("bundle directory must be named by a lowercase SHA-256")
    manifest_path = bundle / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise EvidenceError("bundle is missing regular manifest.json")
    raw = manifest_path.read_bytes()
    if _sha256(raw) != bundle.name:
        raise EvidenceError("manifest SHA256 does not match the bundle directory")
    try:
        manifest = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"invalid manifest JSON: {exc}") from exc
    if not isinstance(manifest, dict) or _canonical_json(manifest) != raw:
        raise EvidenceError("manifest must use exact canonical JSON encoding")
    if manifest.get("schema") != SCHEMA or manifest.get("chainId") != 4663:
        raise EvidenceError("manifest schema or chain binding is invalid")
    scope = manifest.get("scope")
    if not isinstance(scope, dict) or scope.get("kind") != "repository-only":
        raise EvidenceError("manifest is not repository-only evidence")
    if scope.get("excludedClaims") != list(EXCLUDED_CLAIMS):
        raise EvidenceError("manifest excluded-claim boundary is incomplete")

    source = manifest.get("source")
    if not isinstance(source, dict):
        raise EvidenceError("manifest source binding is missing")
    for key in ("commit", "tree"):
        if re.fullmatch(r"[0-9a-f]{40,64}", str(source.get(key, ""))) is None:
            raise EvidenceError(f"manifest source {key} is invalid")

    entries = manifest.get("artifacts")
    if not isinstance(entries, list) or not entries or len(entries) > MAX_FILES:
        raise EvidenceError("manifest artifact set is empty or exceeds its bound")
    expected_files = {PurePosixPath("manifest.json")}
    seen_sources: set[str] = set()
    source_order: list[str] = []
    total_bytes = 0
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"bytes", "path", "sha256", "sourcePath"}:
            raise EvidenceError("manifest artifact entry shape is invalid")
        source_path = str(entry["sourcePath"])
        bundle_path_value = str(entry["path"])
        _safe_relative(source_path)
        safe_bundle_path = _safe_relative(bundle_path_value)
        if bundle_path_value != f"artifacts/{source_path}":
            raise EvidenceError("manifest artifact path does not bind its source path")
        if source_path in seen_sources:
            raise EvidenceError("manifest contains a duplicate source path")
        seen_sources.add(source_path)
        source_order.append(source_path)
        expected_files.add(safe_bundle_path)

        artifact = bundle / Path(*safe_bundle_path.parts)
        if artifact.is_symlink() or not artifact.is_file():
            raise EvidenceError(f"bundle artifact is missing: {bundle_path_value}")
        payload = artifact.read_bytes()
        byte_count = entry["bytes"]
        digest = entry["sha256"]
        if not isinstance(digest, str) or _sha256(payload) != digest:
            raise EvidenceError(f"SHA256 mismatch for {bundle_path_value}")
        if not isinstance(byte_count, int) or byte_count < 0 or byte_count != len(payload):
            raise EvidenceError(f"byte count mismatch for {bundle_path_value}")
        total_bytes += len(payload)
        if total_bytes > MAX_TOTAL_BYTES:
            raise EvidenceError("bundle payload exceeds its byte bound")

    if source_order != sorted(source_order):
        raise EvidenceError("manifest artifact order is not deterministic")
    actual_files = set(_actual_files(bundle))
    if actual_files != expected_files:
        raise EvidenceError("bundle contains missing or unreferenced files")
    return manifest


def _result(bundle: Path, source_commit: str, status: str) -> str:
    return json.dumps(
        {
            "bundleId": f"sha256:{bundle.name}",
            "bundlePath": str(bundle),
            "sourceCommit": source_commit,
            "status": status,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build")
    build_parser.add_argument("--repo-root", type=Path, required=True)
    build_parser.add_argument("--output-root", type=Path, required=True)
    build_parser.add_argument("--source-commit", required=True)
    verify_parser = subparsers.add_parser("verify")
    verify_parser.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            bundle = build_bundle(args.repo_root, args.output_root, args.source_commit)
            print(_result(bundle, args.source_commit.lower(), "built-and-verified"))
        else:
            manifest = verify_bundle(args.bundle)
            print(_result(args.bundle.resolve(), manifest["source"]["commit"], "verified"))
    except (EvidenceError, OSError) as exc:
        print(f"Direct Reward offline evidence: FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
