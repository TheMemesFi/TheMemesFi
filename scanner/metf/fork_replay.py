"""Scanner-owned same-run Forge route replay and strict result parsing."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .admission import EvidenceOrigin, GateResult, GateStatus, evaluate_route_roundtrip
from .source_rebuild import SourceRebuildError, strict_json
from scripts.hermetic_env import (
    HermeticEnvironmentError,
    bind_command,
    closed_environment,
    validate_executable,
)


EXPECTED_TESTS = (
    ("CASHCAT", "testAdmission_CASHCAT()"),
    ("DIH", "testAdmission_DIH()"),
    ("ARROW", "testAdmission_ARROW()"),
    ("MARIAN", "testAdmission_MARIAN()"),
    ("4663", "testAdmission_4663()"),
)
CONTRACT_KEY = "test/fork/AdmissionRoutesFork.t.sol:AdmissionRoutesForkTest"
INPUT_RE = re.compile(r"^native input wei: ([1-9][0-9]*)$")
OUTPUT_RE = re.compile(r"^native output wei: ([1-9][0-9]*)$")
FORGE_VERSION_RE = re.compile(r"^forge Version: ([^\r\n]+)$", re.MULTILINE)
FORGE_COMMIT_RE = re.compile(r"^Commit SHA: ([^\r\n]+)$", re.MULTILINE)
SOLC_VERSION_RE = re.compile(r"^Version: ([^\r\n]+)$", re.MULTILINE)


class ForkReplayError(RuntimeError):
    pass


@dataclass(frozen=True)
class ForkReplay:
    gates: Mapping[str, GateResult]
    archive: bytes
    archive_sha256: str


@dataclass(frozen=True)
class SolcBinding:
    binary: Path
    sha256: str
    version: str
    long_version: str


@dataclass(frozen=True)
class SolcLockBinding:
    sha256: str
    version: str
    long_version: str


def _platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return "darwin-arm64"
    if system == "linux" and machine in ("x86_64", "amd64"):
        return "linux-x86_64"
    raise ForkReplayError("toolchain is not pinned for the active platform")


def _load_toolchain_lock(lock_path: Path) -> Mapping[str, Any]:
    try:
        payload = strict_json(lock_path.read_bytes(), "Forge/Solc lock")
    except (OSError, SourceRebuildError) as exc:
        raise ForkReplayError("pinned Forge/Solc lock is unavailable") from exc
    if (
        not isinstance(payload, Mapping)
        or set(payload) != {"schemaVersion", "forge", "solc"}
        or payload.get("schemaVersion") != 1
    ):
        raise ForkReplayError("Forge/Solc lock schema is invalid")
    return payload


def _file_sha256(path: Path, label: str) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise ForkReplayError("{} is unavailable".format(label)) from exc


def _build_info_metadata(build_info_path: Path) -> Tuple[Mapping[str, Any], ...]:
    records = []
    try:
        paths = sorted(build_info_path.glob("*.json"))
    except OSError as exc:
        raise ForkReplayError("Forge build-info directory is unavailable") from exc
    if not paths:
        raise ForkReplayError("fresh Forge replay did not emit build-info")
    for path in paths:
        try:
            raw = path.read_bytes()
            payload = strict_json(raw, "Forge build-info")
        except (OSError, SourceRebuildError) as exc:
            raise ForkReplayError("Forge build-info is malformed") from exc
        if not isinstance(payload, Mapping):
            raise ForkReplayError("Forge build-info is not an object")
        build_id = payload.get("id")
        language = payload.get("language")
        sources = payload.get("source_id_to_path")
        if (
            not isinstance(build_id, str)
            or not build_id
            or not isinstance(language, str)
            or not isinstance(sources, Mapping)
        ):
            raise ForkReplayError("Forge build-info identity is missing")
        records.append(
            {
                "file": path.name,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "buildId": build_id,
                "language": language,
                "sourceCount": len(sources),
            }
        )
    return tuple(records)


def _artifact_compiler_versions(out_path: Path) -> Tuple[str, ...]:
    versions = set()
    try:
        paths = sorted(out_path.rglob("*.json"))
    except OSError as exc:
        raise ForkReplayError("fresh Forge artifacts are unavailable") from exc
    for path in paths:
        try:
            payload = strict_json(path.read_bytes(), "Forge artifact")
        except (OSError, SourceRebuildError):
            continue
        metadata_raw = payload.get("metadata") if isinstance(payload, Mapping) else None
        if isinstance(metadata_raw, Mapping):
            metadata = metadata_raw
        elif isinstance(metadata_raw, str):
            try:
                metadata = strict_json(
                    metadata_raw.encode(), "Forge artifact metadata"
                )
            except SourceRebuildError as exc:
                raise ForkReplayError(
                    "Forge artifact compiler metadata is malformed"
                ) from exc
        else:
            continue
        compiler = metadata.get("compiler") if isinstance(metadata, Mapping) else None
        version = compiler.get("version") if isinstance(compiler, Mapping) else None
        if not isinstance(version, str) or not version:
            raise ForkReplayError("Forge artifact compiler version is missing")
        versions.add(version)
    if not versions:
        raise ForkReplayError("fresh Forge artifacts contain no compiler metadata")
    return tuple(sorted(versions))


def forge_sha_for_platform(lock_path: Path) -> str:
    payload = _load_toolchain_lock(lock_path)
    forge = payload.get("forge")
    if not isinstance(forge, Mapping) or set(forge) != {"version", "commit", "platforms"}:
        raise ForkReplayError("Forge lock fields are invalid")
    key = _platform_key()
    platforms = forge.get("platforms")
    binding = platforms.get(key) if isinstance(platforms, Mapping) else None
    digest = binding.get("sha256") if isinstance(binding, Mapping) else None
    if (
        not isinstance(binding, Mapping)
        or set(binding) != {"sha256"}
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest.lower()) is None
    ):
        raise ForkReplayError("Forge is not pinned for the active platform")
    return digest.lower()


def solc_lock_binding_for_platform(lock_path: Path) -> SolcLockBinding:
    payload = _load_toolchain_lock(lock_path)
    solc = payload.get("solc")
    if not isinstance(solc, Mapping) or set(solc) != {
        "version",
        "longVersion",
        "platforms",
    }:
        raise ForkReplayError("Solc lock fields are invalid")
    version = solc.get("version")
    long_version = solc.get("longVersion")
    platforms = solc.get("platforms")
    binding = platforms.get(_platform_key()) if isinstance(platforms, Mapping) else None
    digest = binding.get("sha256") if isinstance(binding, Mapping) else None
    if (
        version != "0.8.26"
        or long_version != "0.8.26+commit.8a97fa7a"
        or not isinstance(binding, Mapping)
        or set(binding) != {"sha256"}
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest.lower()) is None
    ):
        raise ForkReplayError("Solc lock binding is invalid")
    return SolcLockBinding(digest.lower(), version, long_version)


def solc_binding_for_platform(
    lock_path: Path, *, binary: Optional[Path] = None
) -> SolcBinding:
    locked = solc_lock_binding_for_platform(lock_path)
    candidates = []
    if binary is not None:
        candidates.append(binary)
    else:
        candidates.extend(
            (
                Path.home()
                / ".svm"
                / locked.version
                / ("solc-" + locked.version),
                Path.home()
                / "Library"
                / "Application Support"
                / "svm"
                / locked.version
                / ("solc-" + locked.version),
            )
        )
        path_binary = shutil.which("solc")
        if path_binary:
            candidates.append(Path(path_binary))
    for candidate in candidates:
        try:
            resolved = validate_executable(candidate, "Solc binary")
            observed = hashlib.sha256(resolved.read_bytes()).hexdigest()
        except (HermeticEnvironmentError, OSError):
            continue
        if observed == locked.sha256:
            return SolcBinding(
                resolved,
                locked.sha256,
                locked.version,
                locked.long_version,
            )
    raise ForkReplayError("pinned Solc 0.8.26 binary is unavailable")


def _sanitized_process_environment(
    replay_environment: Mapping[str, str],
) -> Dict[str, str]:
    return closed_environment(replay_environment)


def parse_forge_results(
    raw_stdout: bytes,
    *,
    maximum_roundtrip_loss_bps: int,
    evidence_sha256: str,
) -> Mapping[str, GateResult]:
    try:
        payload = strict_json(raw_stdout, "Forge JSON")
    except SourceRebuildError as exc:
        raise ForkReplayError(str(exc)) from exc
    if not isinstance(payload, Mapping) or set(payload) != {CONTRACT_KEY}:
        raise ForkReplayError("Forge output does not contain the exact admission contract")
    contract = payload[CONTRACT_KEY]
    if not isinstance(contract, Mapping) or set(contract) != {
        "duration",
        "test_results",
        "warnings",
    }:
        raise ForkReplayError("Forge admission contract result fields are not exact")
    if contract.get("warnings") not in ([], None):
        raise ForkReplayError("Forge admission replay emitted warnings")
    results = contract.get("test_results")
    expected_names = {name for _symbol, name in EXPECTED_TESTS}
    if not isinstance(results, Mapping) or set(results) != expected_names:
        raise ForkReplayError("Forge admission replay did not run exactly five tests")
    gates: Dict[str, GateResult] = {}
    for symbol, test_name in EXPECTED_TESTS:
        result = results[test_name]
        if not isinstance(result, Mapping) or result.get("status") != "Success":
            raise ForkReplayError("{} route replay did not succeed".format(symbol))
        if result.get("reason") is not None or result.get("counterexample") is not None:
            raise ForkReplayError("{} route replay carries failure metadata".format(symbol))
        kind = result.get("kind")
        if (
            not isinstance(kind, Mapping)
            or set(kind) != {"Unit"}
            or not isinstance(kind.get("Unit"), Mapping)
            or isinstance(kind["Unit"].get("gas"), bool)
            or not isinstance(kind["Unit"].get("gas"), int)
            or kind["Unit"]["gas"] <= 0
        ):
            raise ForkReplayError("{} route replay is not a real unit execution".format(symbol))
        decoded = result.get("decoded_logs")
        if not isinstance(decoded, list):
            raise ForkReplayError("{} route replay logs are missing".format(symbol))
        inputs = [INPUT_RE.fullmatch(item) for item in decoded if isinstance(item, str)]
        outputs = [OUTPUT_RE.fullmatch(item) for item in decoded if isinstance(item, str)]
        inputs = [match for match in inputs if match is not None]
        outputs = [match for match in outputs if match is not None]
        if len(inputs) != 1 or len(outputs) != 1:
            raise ForkReplayError("{} route replay amount logs are not exact".format(symbol))
        amount_in = int(inputs[0].group(1))
        amount_out = int(outputs[0].group(1))
        evaluated = evaluate_route_roundtrip(
            {
                "nativeInputWei": amount_in,
                "buyTokenOut": 1,
                "nativeOutputWei": amount_out,
                "buySuccess": True,
                "transferSuccess": True,
                "sellSuccess": True,
            },
            maximum_roundtrip_loss_bps,
        )
        gates[symbol] = GateResult(
            "route_roundtrip",
            evaluated.status,
            "same-run fresh isolated Forge buy-transfer-sell replay; {}".format(
                evaluated.detail
            ),
            (evidence_sha256,),
            EvidenceOrigin.SCANNER_COLLECTOR,
        )
    return gates


def run_forge_replay(
    *,
    repo_root: Path,
    forge_binary: Path,
    forge_sha256: str,
    rpc_url: str,
    snapshot_block: int,
    snapshot_block_hash: str,
    evm_block_number: int,
    maximum_roundtrip_loss_bps: int,
    git_commit: str,
    allowed_untracked_directory: Optional[Path] = None,
    solc_binary: Optional[Path] = None,
) -> ForkReplay:
    if isinstance(evm_block_number, bool) or not isinstance(evm_block_number, int) or evm_block_number <= 0:
        raise ForkReplayError("Robinhood EVM block number is invalid")
    git_environment = _sanitized_process_environment({})
    try:
        git_command = bind_command(
            (
                "git",
                "-C",
                str(repo_root),
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
            ),
            git_environment,
        )
    except HermeticEnvironmentError as exc:
        raise ForkReplayError("Git executable is unavailable") from exc
    status = subprocess.run(
        git_command,
        env=git_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    dirty = []
    allowed = (
        allowed_untracked_directory.resolve()
        if allowed_untracked_directory is not None
        else None
    )
    for entry in status.stdout.split(b"\x00"):
        if not entry:
            continue
        if len(entry) < 4 or entry[:3] != b"?? ":
            dirty.append(entry)
            continue
        path = (repo_root / entry[3:].decode("utf-8", "surrogateescape")).resolve()
        try:
            if allowed is None:
                raise ValueError
            path.relative_to(allowed)
        except ValueError:
            dirty.append(entry)
    if status.returncode != 0 or dirty:
        raise ForkReplayError("same-run Forge replay requires a clean worktree")
    try:
        forge_binary = validate_executable(forge_binary, "Forge binary")
    except HermeticEnvironmentError as exc:
        raise ForkReplayError("active Forge binary is unavailable") from exc
    active_forge_sha = hashlib.sha256(forge_binary.read_bytes()).hexdigest()
    if active_forge_sha != forge_sha256:
        raise ForkReplayError("active Forge binary SHA-256 does not match the pinned toolchain")
    solc_binding = solc_binding_for_platform(
        repo_root / "scanner" / "forge.lock.json", binary=solc_binary
    )
    archived_command = [
        "forge",
        "test",
        "--match-contract",
        "AdmissionRoutesForkTest",
        "--json",
        "--use",
        "<pinned-solc>",
        "--no-auto-detect",
        "--offline",
        "--force",
        "--no-cache",
        "--out",
        "<ephemeral>/out",
        "--cache-path",
        "<ephemeral>/cache",
        "--build-info",
        "--build-info-path",
        "<ephemeral>/build-info",
        "-vv",
    ]
    environment = {
        "FOUNDRY_PROFILE": "routes_fork",
        "RUN_ADMISSION_FORK": "true",
        "ADMISSION_BLOCK": str(snapshot_block),
        "ADMISSION_BLOCK_HASH": snapshot_block_hash,
        "ADMISSION_EVM_BLOCK_NUMBER": str(evm_block_number),
        "MAXIMUM_ROUNDTRIP_LOSS_BPS": str(maximum_roundtrip_loss_bps),
        "FORK_URL": rpc_url,
    }
    process_environment = _sanitized_process_environment(environment)
    version_process = subprocess.run(
        [str(forge_binary), "--version"],
        env=process_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    try:
        version_output = version_process.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ForkReplayError("Forge version output is not UTF-8") from exc
    version_match = FORGE_VERSION_RE.search(version_output)
    commit_match = FORGE_COMMIT_RE.search(version_output)
    if version_process.returncode != 0 or version_match is None or commit_match is None:
        raise ForkReplayError("active Forge version metadata is malformed")
    solc_version_process = subprocess.run(
        [str(solc_binding.binary), "--version"],
        env=process_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    try:
        solc_version_output = solc_version_process.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ForkReplayError("Solc version output is not UTF-8") from exc
    solc_version_match = SOLC_VERSION_RE.search(solc_version_output)
    observed_solc_long_version = (
        solc_version_match.group(1) if solc_version_match is not None else ""
    )
    if (
        solc_version_process.returncode != 0
        or solc_version_match is None
        or (
            observed_solc_long_version != solc_binding.long_version
            and not observed_solc_long_version.startswith(
                solc_binding.long_version + "."
            )
        )
    ):
        raise ForkReplayError("active Solc long-version metadata is invalid")

    with tempfile.TemporaryDirectory(prefix="metf-forge-replay-") as temp:
        ephemeral_root = Path(temp)
        out_path = ephemeral_root / "out"
        cache_path = ephemeral_root / "cache"
        build_info_path = ephemeral_root / "build-info"
        process_command = [
            str(forge_binary),
            "test",
            "--match-contract",
            "AdmissionRoutesForkTest",
            "--json",
            "--use",
            str(solc_binding.binary),
            "--no-auto-detect",
            "--offline",
            "--force",
            "--no-cache",
            "--out",
            str(out_path),
            "--cache-path",
            str(cache_path),
            "--build-info",
            "--build-info-path",
            str(build_info_path),
            "-vv",
        ]
        process = subprocess.run(
            process_command,
            cwd=repo_root / "contracts",
            env=process_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        build_info = _build_info_metadata(build_info_path)
        compiler_versions = _artifact_compiler_versions(out_path)

    if compiler_versions != (solc_binding.long_version,):
        raise ForkReplayError(
            "fresh Forge artifacts do not use the pinned Solc long-version"
        )

    build_metadata = {
        "force": True,
        "noCache": True,
        "ephemeralOutputPaths": True,
        "forgeVersion": version_match.group(1),
        "forgeCommit": commit_match.group(1),
        "forgeVersionOutputSha256": hashlib.sha256(version_process.stdout).hexdigest(),
        "solcBinarySha256": solc_binding.sha256,
        "solcVersionOutputSha256": hashlib.sha256(
            solc_version_process.stdout
        ).hexdigest(),
        "solcCanonicalLongVersion": solc_binding.long_version,
        "foundryTomlSha256": _file_sha256(
            repo_root / "contracts" / "foundry.toml", "foundry.toml"
        ),
        "dependenciesLockSha256": _file_sha256(
            repo_root / "dependencies.lock.json", "dependencies.lock.json"
        ),
        "testSourceSha256": _file_sha256(
            repo_root
            / "contracts"
            / "test"
            / "fork"
            / "AdmissionRoutesFork.t.sol",
            "AdmissionRoutesFork.t.sol",
        ),
        "solcVersions": [solc_binding.version],
        "solcLongVersions": list(compiler_versions),
        "buildInfo": list(build_info),
    }
    archive_payload = {
        "kind": "forge-route-roundtrip-v1",
        "gitCommit": git_commit,
        "forgeSha256": forge_sha256,
        "command": archived_command,
        "cwd": "contracts",
        "environment": environment,
        "buildMetadata": build_metadata,
        "snapshotBlock": snapshot_block,
        "snapshotBlockHash": snapshot_block_hash,
        "evmBlockNumber": evm_block_number,
        "exitCode": process.returncode,
        "stdoutBase64": base64.b64encode(process.stdout).decode("ascii"),
        "stdoutSha256": hashlib.sha256(process.stdout).hexdigest(),
        "stderrBase64": base64.b64encode(process.stderr).decode("ascii"),
        "stderrSha256": hashlib.sha256(process.stderr).hexdigest(),
    }
    archive = (
        json.dumps(archive_payload, sort_keys=True, indent=2, separators=(",", ": "))
        + "\n"
    ).encode()
    digest = hashlib.sha256(archive).hexdigest()
    if process.returncode != 0:
        raise ForkReplayError("same-run Forge route replay failed")
    gates = parse_forge_results(
        process.stdout,
        maximum_roundtrip_loss_bps=maximum_roundtrip_loss_bps,
        evidence_sha256=digest,
    )
    return ForkReplay(gates, archive, digest)
