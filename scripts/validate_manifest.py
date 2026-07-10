#!/usr/bin/env python3
"""Generate and verify a closed, Git-bound mETF release manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Tuple

from hermetic_env import closed_environment


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA = REPOSITORY_ROOT / "release" / "manifest.schema.json"
REQUIRED_GATE_IDS = (
    "dependencies",
    "solidity-format",
    "production-build-sizes",
    "static-analysis",
    "unit",
    "fuzz-10000",
    "invariants-500x128",
    "routes-fork-5",
    "scanner",
    "capacity",
    "website-unit",
    "website-build",
    "website-e2e",
    "public-copy",
)
TOOLCHAIN = {
    "python": "3.13.12",
    "node": "24.18.0",
    "npm": "11.16.0",
    "forge": "1.7.1",
    "cast": "1.7.1",
    "foundryCommit": "4072e48705af9d93e3c0f6e29e93b5e9a40caed8",
    "solidity": "0.8.26",
    "evmVersion": "cancun",
}
DEPENDENCY_NAMES = (
    "forge-std",
    "openzeppelin-contracts",
    "solady",
    "v4-core",
    "v4-periphery",
    "solmate",
    "uniswap-hooks",
)
EVIDENCE_RE = re.compile(
    r"^release/evidence/(4663|46630)/([0-9a-f]{40})/(.+)$"
)
RUNTIME_EVIDENCE_EXCLUDES = {
    "manifest.json",
    "summary.json",
    "logs/manifest.log",
}


class ManifestError(ValueError):
    pass


def _run(root: Path, *args: str, text: bool = True) -> Any:
    try:
        result = subprocess.run(
            args,
            cwd=str(root),
            env=closed_environment(),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
        )
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() if isinstance(exc.stderr, str) else ""
        raise ManifestError("command failed: {}{}".format(" ".join(args), ": " + detail if detail else "")) from exc
    return result.stdout


def _strict_object(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
    value: Dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ManifestError("duplicate JSON key: {}".format(key))
        value[key] = item
    return value


def _load_json(path: Path, label: str) -> Any:
    if path.is_symlink() or not path.is_file():
        raise ManifestError("{} is missing or symlinked: {}".format(label, path))
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_strict_object)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError("{} is not strict UTF-8 JSON: {}".format(label, path)) from exc


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _manifest_digest(manifest: Mapping[str, Any]) -> str:
    value = dict(manifest)
    value.pop("manifestSha256", None)
    return _sha(_canonical(value))


def _type_matches(value: Any, expected: str) -> bool:
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
    }.get(expected, False)


def _schema_validate(value: Any, schema: Mapping[str, Any], root: Mapping[str, Any], path: str = "$") -> None:
    reference = schema.get("$ref")
    if reference is not None:
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise ManifestError("unsupported schema reference at {}".format(path))
        target: Any = root
        for component in reference[2:].split("/"):
            if not isinstance(target, Mapping) or component not in target:
                raise ManifestError("broken schema reference: {}".format(reference))
            target = target[component]
        if not isinstance(target, Mapping):
            raise ManifestError("schema reference is not an object: {}".format(reference))
        _schema_validate(value, target, root, path)
        return
    if "const" in schema and value != schema["const"]:
        raise ManifestError("schema const mismatch at {}".format(path))
    if "enum" in schema and value not in schema["enum"]:
        raise ManifestError("schema enum mismatch at {}".format(path))
    expected = schema.get("type")
    if expected is not None and (not isinstance(expected, str) or not _type_matches(value, expected)):
        raise ManifestError("schema type mismatch at {}".format(path))
    if isinstance(value, dict):
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        if not isinstance(required, list) or not isinstance(properties, Mapping):
            raise ManifestError("invalid object schema at {}".format(path))
        missing = [key for key in required if key not in value]
        if missing:
            raise ManifestError("schema missing {} at {}".format(", ".join(missing), path))
        if schema.get("additionalProperties") is False:
            extras = set(value) - set(properties)
            if extras:
                raise ManifestError("schema extra keys {} at {}".format(sorted(extras), path))
        for key, item in value.items():
            child = properties.get(key)
            if isinstance(child, Mapping):
                _schema_validate(item, child, root, "{}.{}".format(path, key))
    elif isinstance(value, list):
        if len(value) < int(schema.get("minItems", 0)):
            raise ManifestError("schema minItems mismatch at {}".format(path))
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise ManifestError("schema maxItems mismatch at {}".format(path))
        child = schema.get("items")
        if isinstance(child, Mapping):
            for index, item in enumerate(value):
                _schema_validate(item, child, root, "{}[{}]".format(path, index))
    elif isinstance(value, str):
        if len(value) < int(schema.get("minLength", 0)):
            raise ManifestError("schema minLength mismatch at {}".format(path))
        pattern = schema.get("pattern")
        if pattern is not None and (not isinstance(pattern, str) or re.search(pattern, value) is None):
            raise ManifestError("schema pattern mismatch at {}".format(path))
    elif isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < int(schema["minimum"]):
            raise ManifestError("schema minimum mismatch at {}".format(path))
        if "maximum" in schema and value > int(schema["maximum"]):
            raise ManifestError("schema maximum mismatch at {}".format(path))


def _clean(root: Path) -> None:
    status = _run(root, "git", "status", "--porcelain=v1", "--untracked-files=all")
    if status.strip():
        raise ManifestError("release subject worktree is not clean")


def _commit(root: Path) -> str:
    value = _run(root, "git", "rev-parse", "HEAD").strip()
    if re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ManifestError("HEAD is not a full Git commit")
    return value


def _tree(root: Path, commit: str) -> str:
    value = _run(root, "git", "rev-parse", "{}^{{tree}}".format(commit)).strip()
    if re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ManifestError("subject tree is not a full Git object id")
    return value


def _tracked_files(root: Path) -> Tuple[str, ...]:
    raw = _run(root, "git", "ls-files", "-s", "-z", text=False)
    files: List[str] = []
    for row in raw.split(b"\x00"):
        if not row:
            continue
        try:
            metadata, path_raw = row.split(b"\t", 1)
            mode = metadata.split(b" ", 1)[0]
            path = path_raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise ManifestError("git index contains a malformed path") from exc
        if mode == b"160000":
            continue
        normalized = _relative_path(path)
        candidate = root / normalized
        if candidate.is_symlink() or not candidate.is_file():
            raise ManifestError("tracked artifact is missing or symlinked: {}".format(normalized))
        files.append(normalized)
    if not files or len(set(files)) != len(files):
        raise ManifestError("tracked file set is empty or duplicated")
    return tuple(sorted(files))


def _relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ManifestError("artifact path is not a canonical relative POSIX path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ManifestError("artifact path is not a canonical relative POSIX path")
    return path.as_posix()


def _file_sha(root: Path, relative: str) -> str:
    path = root / _relative_path(relative)
    if path.is_symlink() or not path.is_file():
        raise ManifestError("artifact is missing or symlinked: {}".format(relative))
    return _sha(path.read_bytes())


def _git_blob_sha256(root: Path, commit: str, relative: str) -> str:
    raw = _run(root, "git", "show", "{}:{}".format(commit, _relative_path(relative)), text=False)
    return _sha(raw)


def _is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    result = subprocess.run(
        ("git", "merge-base", "--is-ancestor", ancestor, descendant),
        cwd=str(root),
        env=closed_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode not in (0, 1):
        raise ManifestError("cannot evaluate Git ancestry")
    return result.returncode == 0


def _archive_commit(root: Path, relative: str) -> str:
    value = _run(root, "git", "log", "-1", "--format=%H", "--", relative).strip()
    if re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise ManifestError("evidence has no archive commit: {}".format(relative))
    return value


def _dependency_lock(root: Path) -> List[Dict[str, str]]:
    value = _load_json(root / "dependencies.lock.json", "dependency lock")
    if not isinstance(value, Mapping) or set(value) != {"version", "dependencies"}:
        raise ManifestError("dependency lock fields are not closed")
    if value.get("version") != 1 or not isinstance(value.get("dependencies"), list):
        raise ManifestError("dependency lock version or list is invalid")
    normalized: List[Dict[str, str]] = []
    for index, item in enumerate(value["dependencies"]):
        if not isinstance(item, Mapping) or set(item) != {
            "name",
            "repository",
            "commit",
            "localPath",
        }:
            raise ManifestError("dependency lock entry fields are not closed")
        expected_name = DEPENDENCY_NAMES[index] if index < len(DEPENDENCY_NAMES) else None
        name = item.get("name")
        repository = item.get("repository")
        commit = item.get("commit")
        local_path = item.get("localPath")
        if (
            name != expected_name
            or not isinstance(repository, str)
            or not repository.startswith("https://")
            or re.fullmatch(r"[0-9a-f]{40}", str(commit)) is None
            or local_path != "contracts/lib/{}".format(name)
        ):
            raise ManifestError("dependency lock identity is invalid at index {}".format(index))
        normalized.append(
            {
                "name": str(name),
                "repository": repository,
                "commit": str(commit),
                "localPath": str(local_path),
            }
        )
    if len(normalized) != len(DEPENDENCY_NAMES):
        raise ManifestError("dependency lock must contain exactly seven approved dependencies")
    return normalized


def gate_specification(logs_root: Path) -> List[Dict[str, Any]]:
    """Return the exact command contract implemented by the release dispatcher."""

    try:
        from release_gate import build_gates
    except ImportError as exc:
        raise ManifestError("canonical release gate specification is unavailable") from exc
    return [
        {
            "id": gate.gate_id,
            "command": [command.display() for command in gate.commands],
        }
        for gate in build_gates(logs_root.resolve())
    ]


def gate_specification_digest(logs_root: Path) -> str:
    return _sha(_canonical(gate_specification(logs_root)))


def _load_gates(path: Path, logs_root: Path) -> List[Dict[str, Any]]:
    value = _load_json(path, "release gate results")
    if not isinstance(value, list):
        raise ManifestError("release gate results must be an array")
    gates: List[Dict[str, Any]] = []
    specification = gate_specification(logs_root)
    for expected, item in zip(specification, value):
        expected_id = expected["id"]
        if not isinstance(item, Mapping) or set(item) != {"id", "status", "command", "logPath"}:
            raise ManifestError("release gate result fields are not closed")
        if item.get("id") != expected_id or item.get("status") != "passed":
            raise ManifestError("release gates are missing, reordered, skipped or failed")
        command = item.get("command")
        if not isinstance(command, list) or not command or any(not isinstance(part, str) or not part for part in command):
            raise ManifestError("release gate command is malformed")
        if command != expected["command"]:
            raise ManifestError("release gate command differs from canonical specification: {}".format(expected_id))
        log_path = _relative_path(item.get("logPath"))
        log_file = logs_root / log_path
        if log_file.is_symlink() or not log_file.is_file():
            raise ManifestError("release gate log is missing or symlinked: {}".format(log_path))
        gates.append(
            {
                "id": expected_id,
                "status": "passed",
                "command": list(command),
                "logPath": log_path,
                "logSha256": _sha(log_file.read_bytes()),
            }
        )
    if len(value) != len(REQUIRED_GATE_IDS):
        raise ManifestError("release gate count is not exact")
    return gates


def _runtime_evidence(logs_root: Path) -> List[Dict[str, str]]:
    logs_root = logs_root.resolve()
    if logs_root.is_symlink() or not logs_root.is_dir():
        raise ManifestError("release evidence root is missing or symlinked")
    evidence: List[Dict[str, str]] = []
    for candidate in sorted(logs_root.rglob("*")):
        if candidate.is_symlink():
            raise ManifestError("release evidence contains a symlink")
        if not candidate.is_file():
            continue
        relative = _relative_path(candidate.relative_to(logs_root).as_posix())
        if relative in RUNTIME_EVIDENCE_EXCLUDES:
            continue
        evidence.append({"path": relative, "sha256": _sha(candidate.read_bytes())})
    if not evidence:
        raise ManifestError("release evidence file set is empty")
    return evidence


def generate_manifest(root: Path, schema_path: Path, gate_results: Path, logs_root: Path) -> Dict[str, Any]:
    root = root.resolve()
    _clean(root)
    commit = _commit(root)
    schema_sha = _file_sha(root, schema_path.resolve().relative_to(root).as_posix())
    artifacts: List[Dict[str, str]] = []
    evidence: List[Dict[str, Any]] = []
    for relative in _tracked_files(root):
        match = EVIDENCE_RE.fullmatch(relative)
        if match:
            chain_id = int(match.group(1))
            tested_commit = match.group(2)
            archive_commit = _archive_commit(root, relative)
            if not _is_ancestor(root, tested_commit, archive_commit) or not _is_ancestor(root, archive_commit, commit):
                raise ManifestError("evidence Git provenance is not ancestral: {}".format(relative))
            digest = _file_sha(root, relative)
            if _git_blob_sha256(root, archive_commit, relative) != digest:
                raise ManifestError("evidence differs from its archive commit: {}".format(relative))
            evidence.append(
                {
                    "path": relative,
                    "sha256": digest,
                    "chainId": chain_id,
                    "testedCommit": tested_commit,
                    "archiveCommit": archive_commit,
                }
            )
        else:
            digest = _file_sha(root, relative)
            if _git_blob_sha256(root, commit, relative) != digest:
                raise ManifestError("artifact differs from subject commit: {}".format(relative))
            artifacts.append({"path": relative, "sha256": digest})
    manifest: Dict[str, Any] = {
        "manifestType": "metf.phase0.release-verification",
        "schemaVersion": 1,
        "schemaSha256": schema_sha,
        "gateSpecificationSha256": gate_specification_digest(logs_root),
        "subject": {"commit": commit, "tree": _tree(root, commit), "clean": True},
        "toolchain": dict(TOOLCHAIN),
        "dependencies": _dependency_lock(root),
        "gates": _load_gates(gate_results, logs_root),
        "artifacts": artifacts,
        "evidence": evidence,
        "runEvidence": _runtime_evidence(logs_root),
    }
    manifest["manifestSha256"] = _manifest_digest(manifest)
    validate_manifest(manifest, root, schema_path, logs_root)
    return manifest


def validate_manifest(manifest: Any, root: Path, schema_path: Path, logs_root: Path) -> None:
    root = root.resolve()
    if not isinstance(manifest, Mapping):
        raise ManifestError("release manifest must be an object")
    schema = _load_json(schema_path, "release manifest schema")
    if not isinstance(schema, Mapping):
        raise ManifestError("release manifest schema must be an object")
    _schema_validate(manifest, schema, schema)
    if manifest.get("manifestSha256") != _manifest_digest(manifest):
        raise ManifestError("release manifest hash mismatch")
    _clean(root)
    commit = _commit(root)
    subject = manifest["subject"]
    if subject != {"commit": commit, "tree": _tree(root, commit), "clean": True}:
        raise ManifestError("release manifest subject differs from clean HEAD")
    schema_relative = schema_path.resolve().relative_to(root).as_posix()
    if manifest.get("schemaSha256") != _file_sha(root, schema_relative):
        raise ManifestError("release manifest schema hash mismatch")
    if manifest.get("gateSpecificationSha256") != gate_specification_digest(logs_root):
        raise ManifestError("release gate specification hash mismatch")
    if manifest.get("toolchain") != TOOLCHAIN:
        raise ManifestError("release manifest toolchain policy mismatch")
    if manifest.get("dependencies") != _dependency_lock(root):
        raise ManifestError("release manifest dependency lock mismatch")

    gates = manifest.get("gates")
    if not isinstance(gates, list) or [item.get("id") for item in gates if isinstance(item, Mapping)] != list(REQUIRED_GATE_IDS):
        raise ManifestError("release gate order is not exact")
    expected_gates = gate_specification(logs_root)
    for item, expected in zip(gates, expected_gates):
        if not isinstance(item, Mapping) or item.get("status") != "passed":
            raise ManifestError("release gate is not passed")
        if item.get("id") != expected["id"] or item.get("command") != expected["command"]:
            raise ManifestError("release gate command contract mismatch")
        log_path = _relative_path(item.get("logPath"))
        log_file = logs_root / log_path
        if log_file.is_symlink() or not log_file.is_file() or item.get("logSha256") != _sha(log_file.read_bytes()):
            raise ManifestError("release gate log hash mismatch: {}".format(log_path))

    run_evidence = manifest.get("runEvidence")
    if not isinstance(run_evidence, list) or run_evidence != _runtime_evidence(logs_root):
        raise ManifestError("release runtime evidence inventory mismatch")
    try:
        from validate_playwright_evidence import validate_playwright_evidence

        browser = validate_playwright_evidence(logs_root / "e2e")
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        raise ManifestError("release browser evidence is not independently valid") from exc
    if browser.get("tests") != 52 or browser.get("screenshots") != 52:
        raise ManifestError("release browser evidence matrix is incomplete")

    tracked = set(_tracked_files(root))
    seen: set[str] = set()
    artifacts = manifest.get("artifacts")
    evidence = manifest.get("evidence")
    if not isinstance(artifacts, list) or not isinstance(evidence, list):
        raise ManifestError("artifact/evidence sets must be arrays")
    for item in artifacts:
        if not isinstance(item, Mapping) or set(item) != {"path", "sha256"}:
            raise ManifestError("artifact fields are not closed")
        relative = _relative_path(item.get("path"))
        if EVIDENCE_RE.fullmatch(relative) or relative in seen:
            raise ManifestError("artifact is misplaced or duplicated: {}".format(relative))
        seen.add(relative)
        digest = _file_sha(root, relative)
        if item.get("sha256") != digest or _git_blob_sha256(root, commit, relative) != digest:
            raise ManifestError("artifact hash mismatch: {}".format(relative))
    for item in evidence:
        if not isinstance(item, Mapping) or set(item) != {"path", "sha256", "chainId", "testedCommit", "archiveCommit"}:
            raise ManifestError("evidence fields are not closed")
        relative = _relative_path(item.get("path"))
        match = EVIDENCE_RE.fullmatch(relative)
        if match is None or relative in seen:
            raise ManifestError("evidence is outside its declared commit path: {}".format(relative))
        seen.add(relative)
        chain_id = int(match.group(1))
        tested_commit = match.group(2)
        archive_commit = item.get("archiveCommit")
        if item.get("chainId") != chain_id or item.get("testedCommit") != tested_commit:
            raise ManifestError("evidence path provenance mismatch: {}".format(relative))
        if not isinstance(archive_commit, str) or not _is_ancestor(root, tested_commit, archive_commit) or not _is_ancestor(root, archive_commit, commit):
            raise ManifestError("evidence commit provenance mismatch: {}".format(relative))
        digest = _file_sha(root, relative)
        if item.get("sha256") != digest or _git_blob_sha256(root, archive_commit, relative) != digest:
            raise ManifestError("evidence hash/archive mismatch: {}".format(relative))
    if seen != tracked:
        raise ManifestError("manifest tracked-file coverage mismatch")


def _write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate")
    generate.add_argument("--root", type=Path, default=REPOSITORY_ROOT)
    generate.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    generate.add_argument("--gate-results", type=Path, required=True)
    generate.add_argument("--logs-root", type=Path, required=True)
    generate.add_argument("--output", type=Path, required=True)
    validate = subparsers.add_parser("validate")
    validate.add_argument("--root", type=Path, default=REPOSITORY_ROOT)
    validate.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    validate.add_argument("--manifest", type=Path, required=True)
    validate.add_argument("--logs-root", type=Path, required=True)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "generate":
            root = args.root.resolve()
            output = args.output.resolve()
            try:
                output.relative_to(root)
            except ValueError:
                pass
            else:
                raise ManifestError("generated release manifest must be outside the subject worktree")
            manifest = generate_manifest(root, args.schema.resolve(), args.gate_results, args.logs_root)
            _write(output, manifest)
            print("release manifest generated: {}".format(output))
        else:
            manifest = _load_json(args.manifest, "release manifest")
            validate_manifest(manifest, args.root, args.schema.resolve(), args.logs_root)
            print("release manifest valid: {}".format(manifest["manifestSha256"]))
    except (ManifestError, OSError, ValueError) as exc:
        print("release manifest check failed: {}".format(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
