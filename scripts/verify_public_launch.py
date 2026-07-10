#!/usr/bin/env python3
"""Run the mandatory read-only gate that may attest a verified-live receipt.

This is deliberately separate from the reproducible code-release gate: it
requires the already deployed contracts, a confirmed L1 assertion, the live
production quote endpoint and two server-side read-only RPC URLs. It never
signs or broadcasts a transaction.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
from typing import Any, Callable, Mapping, Optional


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_canonical_checkpoint import _atomic_write, _rpc_request, build_canonical_checkpoint
from collect_live_quote_probes import collect_live_quote_probes
from json_schema import load_json, validate_json_schema
from hermetic_env import closed_environment, validate_executable
from scanner.metf.receipt_trie import ReceiptTrieError, block_header_hash
from scanner.metf.rpc import HttpJsonTransport
from validate_public_deployment import (
    LAUNCH_GATE_SOURCE_PATHS,
    _artifact,
    _git_blob,
    validate_public_deployment,
    validate_public_deployment_candidate,
)


GATE_SOURCE_PATHS = LAUNCH_GATE_SOURCE_PATHS
MAX_GATE_PROBE_AGE_SECONDS = 15


class PublicLaunchGateError(ValueError):
    pass


Builder = Callable[..., Mapping[str, Any]]
Collector = Callable[..., Mapping[str, Any]]
Validator = Callable[..., Mapping[str, Any]]
SourceVerifier = Callable[[Path, str], list[dict[str, str]]]
BlockObserver = Callable[..., Mapping[str, Any]]
QuoteVerifier = Callable[..., Mapping[str, Any]]
Clock = Callable[[], datetime]


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def _semantic_sha(value: Any) -> str:
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _relative(path: Path, root: Path, label: str) -> str:
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise PublicLaunchGateError("{} must stay inside the repository".format(label)) from exc
    candidate = PurePosixPath(relative)
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise PublicLaunchGateError("{} path is not canonical".format(label))
    return candidate.as_posix()


def _utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise PublicLaunchGateError("{} must be timezone-aware".format(label))
    return value.astimezone(timezone.utc)


def _parse_utc(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise PublicLaunchGateError("{} is not UTC".format(label))
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PublicLaunchGateError("{} is malformed".format(label)) from exc
    return _utc(parsed, label)


def _verify_gate_sources(root: Path, commit: str) -> list[dict[str, str]]:
    rows = []
    for relative in GATE_SOURCE_PATHS:
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise PublicLaunchGateError("launch-gate source is missing: {}".format(relative))
        raw = path.read_bytes()
        if _git_blob(root, commit, relative, "launch-gate source") != raw:
            raise PublicLaunchGateError("launch-gate source differs from public receipt commit: {}".format(relative))
        rows.append({"path": relative, "sha256": _sha(raw)})
    return rows


def verify_live_probe_blocks(
    probes: Mapping[str, Any],
    *,
    chain_id: int,
    rpc_url: str,
    evidence_root: Path,
    repo_root: Path,
    rpc_transport: Optional[Callable[[bytes], bytes]] = None,
) -> dict[str, dict[str, str]]:
    transport = rpc_transport or HttpJsonTransport(rpc_url, timeout=15)
    _chain_raw, chain_response = _rpc_request(
        transport,
        request_id=200,
        method="eth_chainId",
        params=[],
        label="live-probe L2 chain-id response",
    )
    if chain_response.get("result") != hex(chain_id):
        raise PublicLaunchGateError("live-probe observer RPC is connected to the wrong L2 chain")
    references: dict[str, dict[str, str]] = {}
    created: list[Path] = []
    try:
        for index, mode in enumerate(("finalizedBuy", "recoverySell", "degradedSell")):
            probe = probes.get(mode)
            observed = probe.get("observedBlock") if isinstance(probe, Mapping) else None
            if not isinstance(observed, Mapping) or not isinstance(observed.get("number"), int):
                raise PublicLaunchGateError("{} live probe lacks its observed block".format(mode))
            raw, response = _rpc_request(
                transport,
                request_id=201 + index,
                method="eth_getBlockByNumber",
                params=[hex(int(observed["number"])), False],
                label="{} independent L2 block response".format(mode),
            )
            block = response.get("result")
            if not isinstance(block, Mapping):
                raise PublicLaunchGateError("{} independent L2 block is unavailable".format(mode))
            try:
                reconstructed = block_header_hash(block)
                block_number = int(str(block.get("number")), 16)
                timestamp = int(str(block.get("timestamp")), 16)
            except (ReceiptTrieError, TypeError, ValueError) as exc:
                raise PublicLaunchGateError("{} independent L2 header is malformed".format(mode)) from exc
            if (
                reconstructed.lower() != str(block.get("hash") or "").lower()
                or reconstructed.lower() != str(observed.get("hash") or "").lower()
                or block_number != observed.get("number")
                or timestamp != observed.get("timestamp")
            ):
                raise PublicLaunchGateError("{} quote block differs from the independent L2 header".format(mode))
            digest = _sha(raw)
            target = evidence_root / "quote-probe-{}-l2-block-{}.json".format(mode, digest)
            existed = target.exists()
            _atomic_write(target, raw)
            if not existed:
                created.append(target)
            references[mode] = {
                "path": _relative(target, repo_root, "{} L2 block evidence".format(mode)),
                "sha256": digest,
            }
    except Exception:
        for target in reversed(created):
            target.unlink(missing_ok=True)
        raise
    return references


def verify_live_quote_outputs(
    candidate: Mapping[str, Any],
    probes: Mapping[str, Any],
    *,
    rpc_url: str,
    repo_root: Path,
) -> dict[str, str]:
    root = repo_root.resolve()
    chain_id = int(candidate["chainId"])
    commit = str(candidate["gitCommit"])
    manifest_probes: dict[str, Any] = {}
    for mode in ("finalizedBuy", "recoverySell", "degradedSell"):
        probe = probes.get(mode)
        if not isinstance(probe, Mapping):
            raise PublicLaunchGateError("{} live quote verification probe is malformed".format(mode))
        _request_path, request = _artifact(
            probe.get("request"),
            root=root,
            chain_id=chain_id,
            commit=commit,
            label="{} live quote verification request".format(mode),
        )
        _response_path, response = _artifact(
            probe.get("response"),
            root=root,
            chain_id=chain_id,
            commit=commit,
            label="{} live quote verification response".format(mode),
        )
        if not isinstance(request, Mapping) or not isinstance(response, Mapping):
            raise PublicLaunchGateError("{} live quote verification artifacts are malformed".format(mode))
        manifest_probes[mode] = {
            "request": dict(request),
            "response": dict(response),
            "observedBlock": probe.get("observedBlock"),
        }
    manifest = json.dumps(
        {"candidate": candidate, "probes": manifest_probes},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    if len(manifest.encode("utf-8")) > 500_000:
        raise PublicLaunchGateError("live quote verification manifest is oversized")
    verifier_relative = "website/tests/live-quote-attestation.test.ts"
    verifier_path = root / verifier_relative
    vitest = validate_executable(root / "website" / "node_modules" / ".bin" / "vitest", "vitest")
    result = subprocess.run(
        [str(vitest), "run", "tests/live-quote-attestation.test.ts", "--reporter=basic"],
        cwd=root / "website",
        env=closed_environment(
            {
                "METF_LIVE_QUOTE_ATTESTATION": "1",
                "METF_LIVE_QUOTE_MANIFEST_JSON": manifest,
                "METF_ATTESTATION_RPC_URL": rpc_url,
            }
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0 or "LIVE_QUOTE_ATTESTATION_PASS" not in output:
        raise PublicLaunchGateError("independent pinned quote recomputation failed")
    return {
        "status": "passed",
        "challengeSetSha256": _sha(_canonical_bytes(probes)),
        "verifierSourceSha256": _sha(verifier_path.read_bytes()),
    }


def verify_public_launch(
    *,
    receipt_path: Path,
    deployment_path: Path,
    attestation_output: Path,
    final_receipt_output: Path,
    l2_rpc_url: str,
    l1_rpc_url: str,
    repo_root: Path = ROOT,
    builder: Optional[Builder] = None,
    collector: Optional[Collector] = None,
    validator: Optional[Validator] = None,
    final_validator: Optional[Validator] = None,
    block_observer: Optional[BlockObserver] = None,
    quote_verifier: Optional[QuoteVerifier] = None,
    source_verifier: Optional[SourceVerifier] = None,
    expected_ci_commit: Optional[str] = None,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> dict[str, Any]:
    root = repo_root.resolve()
    if not l2_rpc_url.startswith("https://") or not l1_rpc_url.startswith("https://"):
        raise PublicLaunchGateError("both launch-gate RPC URLs must be HTTPS")
    if (
        receipt_path.is_symlink()
        or deployment_path.is_symlink()
        or attestation_output.is_symlink()
        or final_receipt_output.is_symlink()
    ):
        raise PublicLaunchGateError("launch-gate paths must not be symlinks")
    receipt_resolved = receipt_path.resolve()
    deployment_resolved = deployment_path.resolve()
    final_receipt_resolved = final_receipt_output.resolve()
    _relative(receipt_resolved, root, "public receipt")
    _relative(deployment_resolved, root, "Task-10 receipt")
    _relative(final_receipt_resolved, root, "final public receipt")
    receipt = load_json(receipt_resolved, "public deployment receipt")
    if not isinstance(receipt, Mapping):
        raise PublicLaunchGateError("public deployment candidate must be an object")
    if (
        receipt.get("receiptType") != "metf.phase0.public-deployment-candidate"
        or receipt.get("status") != "launch-candidate"
    ):
        raise PublicLaunchGateError("launch gate accepts only a non-public deployment candidate")
    chain_id = receipt.get("chainId")
    commit = receipt.get("gitCommit")
    if not isinstance(chain_id, int) or isinstance(chain_id, bool) or not isinstance(commit, str):
        raise PublicLaunchGateError("public receipt chain/commit is malformed")
    if expected_ci_commit is not None and expected_ci_commit != commit:
        raise PublicLaunchGateError("CI checkout commit differs from the public receipt commit")
    evidence = receipt.get("evidence")
    if not isinstance(evidence, Mapping) or not isinstance(evidence.get("canonicalCheckpoint"), Mapping):
        raise PublicLaunchGateError("public receipt lacks its canonical checkpoint reference")
    checkpoint_reference = evidence["canonicalCheckpoint"]
    checkpoint_relative = checkpoint_reference.get("path")
    checkpoint_sha = checkpoint_reference.get("sha256")
    if not isinstance(checkpoint_relative, str) or not isinstance(checkpoint_sha, str):
        raise PublicLaunchGateError("canonical checkpoint reference is malformed")
    checkpoint_output = root / checkpoint_relative
    expected_prefix = "release/evidence/{}/{}/".format(chain_id, commit)
    if not _relative(receipt_resolved, root, "public deployment candidate").startswith(expected_prefix):
        raise PublicLaunchGateError("public deployment candidate is outside the commit evidence directory")
    if not _relative(checkpoint_output, root, "canonical checkpoint").startswith(expected_prefix):
        raise PublicLaunchGateError("canonical checkpoint is outside the commit evidence directory")
    attestation_relative = _relative(attestation_output, root, "public launch attestation")
    if not attestation_relative.startswith(expected_prefix):
        raise PublicLaunchGateError("public launch attestation is outside the commit evidence directory")
    if len({receipt_resolved, deployment_resolved, attestation_output.resolve(), final_receipt_resolved}) != 4:
        raise PublicLaunchGateError("launch-gate inputs and outputs must be distinct")
    live_checkpoint_output = attestation_output.with_name("public-launch-live-checkpoint.json")
    live_checkpoint_relative = _relative(live_checkpoint_output, root, "live checkpoint recheck")
    if not live_checkpoint_relative.startswith(expected_prefix):
        raise PublicLaunchGateError("live checkpoint recheck is outside the commit evidence directory")

    started = _utc(clock(), "launch-gate start clock")
    build = builder or build_canonical_checkpoint
    collect = collector or collect_live_quote_probes
    validate = validator or validate_public_deployment_candidate
    validate_final = final_validator or validate_public_deployment
    verify_sources = source_verifier or _verify_gate_sources
    source_rows = verify_sources(root, commit)
    validated = validate(receipt_resolved, repo_root=root)
    if (
        validated.get("receiptType") != "metf.phase0.public-deployment-candidate"
        or validated.get("status") != "launch-candidate"
    ):
        raise PublicLaunchGateError("deployment candidate validator did not accept launch-candidate")
    checkpoint = build(
        deployment_path=deployment_resolved,
        public_draft_path=receipt_resolved,
        output_path=live_checkpoint_output,
        rpc_url=l2_rpc_url,
        l1_rpc_url=l1_rpc_url,
        repo_root=root,
    )
    if not checkpoint_output.is_file() or _sha(checkpoint_output.read_bytes()) != checkpoint_sha:
        raise PublicLaunchGateError("archived checkpoint differs from the public receipt")
    archived_checkpoint = load_json(checkpoint_output, "archived canonical checkpoint")
    if not isinstance(archived_checkpoint, Mapping) or not live_checkpoint_output.is_file():
        raise PublicLaunchGateError("live-built checkpoint recheck is missing")
    stable_checkpoint_keys = (
        "checkpointType",
        "schemaVersion",
        "trustStatus",
        "chainId",
        "gitCommit",
        "deploymentReceiptSha256",
        "explorerBlockUrl",
        "rawHeader",
        "block",
    )
    if any(checkpoint.get(key) != archived_checkpoint.get(key) for key in stable_checkpoint_keys):
        raise PublicLaunchGateError("live-built checkpoint block identity differs from the archived checkpoint")
    archived_l1 = archived_checkpoint.get("l1Confirmation")
    live_l1 = checkpoint.get("l1Confirmation")
    if (
        not isinstance(archived_l1, Mapping)
        or not isinstance(live_l1, Mapping)
        or archived_l1.get("chainId") != live_l1.get("chainId")
        or archived_l1.get("transactionHash") != live_l1.get("transactionHash")
    ):
        raise PublicLaunchGateError("live-built L1 confirmation differs from the archived checkpoint")
    probes = collect(receipt_resolved, repo_root=root)
    if not isinstance(probes, Mapping) or set(probes) != {"finalizedBuy", "recoverySell", "degradedSell"}:
        raise PublicLaunchGateError("live quote collector did not return all three challenges")
    observe_blocks = block_observer or verify_live_probe_blocks
    live_probe_blocks = observe_blocks(
        probes,
        chain_id=int(chain_id),
        rpc_url=l2_rpc_url,
        evidence_root=attestation_output.parent,
        repo_root=root,
    )
    if not isinstance(live_probe_blocks, Mapping) or set(live_probe_blocks) != {
        "finalizedBuy",
        "recoverySell",
        "degradedSell",
    }:
        raise PublicLaunchGateError("independent L2 observer did not return all three quote blocks")
    verify_quotes = quote_verifier or verify_live_quote_outputs
    live_quote_verification = verify_quotes(
        receipt,
        probes,
        rpc_url=l2_rpc_url,
        repo_root=root,
    )
    expected_challenge_sha = _sha(_canonical_bytes(probes))
    if (
        not isinstance(live_quote_verification, Mapping)
        or live_quote_verification.get("status") != "passed"
        or live_quote_verification.get("challengeSetSha256") != expected_challenge_sha
        or live_quote_verification.get("verifierSourceSha256")
        != _sha((root / "website" / "tests" / "live-quote-attestation.test.ts").read_bytes())
    ):
        raise PublicLaunchGateError("independent pinned quote recomputation did not bind the challenge set")
    completed = _utc(clock(), "launch-gate completion clock")
    if completed < started:
        raise PublicLaunchGateError("launch-gate clock moved backwards")
    for mode, probe in probes.items():
        if not isinstance(probe, Mapping):
            raise PublicLaunchGateError("{} live probe is malformed".format(mode))
        passed = _parse_utc(probe.get("passedAtUtc"), "{} live probe time".format(mode))
        age = (completed - passed).total_seconds()
        if age < 0 or age > MAX_GATE_PROBE_AGE_SECONDS:
            raise PublicLaunchGateError("{} live probe is not fresh at gate completion".format(mode))
    checkpoint_blockscout = checkpoint.get("blockscout") if isinstance(checkpoint, Mapping) else None
    checkpoint_l1 = checkpoint.get("l1Confirmation") if isinstance(checkpoint, Mapping) else None
    if not isinstance(checkpoint_blockscout, Mapping) or not isinstance(checkpoint_l1, Mapping):
        raise PublicLaunchGateError("live-built checkpoint lacks confirmation provenance")
    attestation = {
        "attestationType": "metf.phase0.public-launch-gate",
        "schemaVersion": 1,
        "status": "passed",
        "chainId": chain_id,
        "gitCommit": commit,
        "startedAtUtc": started.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "completedAtUtc": completed.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "candidateReceipt": {
            "path": _relative(receipt_resolved, root, "public deployment candidate"),
            "sha256": _sha(receipt_resolved.read_bytes()),
        },
        "candidateReceiptIdentitySha256": _semantic_sha(receipt),
        "canonicalCheckpoint": {"path": checkpoint_relative, "sha256": checkpoint_sha},
        "liveCheckpoint": {
            "path": live_checkpoint_relative,
            "sha256": _sha(live_checkpoint_output.read_bytes()),
        },
        "blockscoutResponse": checkpoint_blockscout.get("response"),
        "l1ConfirmationReceipt": checkpoint_l1.get("receipt"),
        "liveChallengeSetSha256": expected_challenge_sha,
        "liveProbes": dict(probes),
        "liveProbeBlocks": dict(live_probe_blocks),
        "liveQuoteVerification": dict(live_quote_verification),
        "gateSources": source_rows,
    }
    validate_json_schema(attestation, root / "release" / "public-launch-attestation.schema.json")
    attestation_raw = _canonical_bytes(attestation)
    final_receipt = deepcopy(receipt)
    final_receipt["receiptType"] = "metf.phase0.public-deployment"
    final_receipt["status"] = "verified-live"
    final_evidence = dict(final_receipt["evidence"])
    final_evidence["launchAttestation"] = {
        "path": attestation_relative,
        "sha256": _sha(attestation_raw),
    }
    final_receipt["evidence"] = final_evidence
    final_raw = _canonical_bytes(final_receipt)
    created_attestation = not attestation_output.exists()
    created_final = not final_receipt_output.exists()
    try:
        _atomic_write(attestation_output, attestation_raw)
        _atomic_write(final_receipt_output, final_raw)
        validated_final = validate_final(final_receipt_resolved, repo_root=root)
        if (
            validated_final.get("receiptType") != "metf.phase0.public-deployment"
            or validated_final.get("status") != "verified-live"
        ):
            raise PublicLaunchGateError("final public receipt validator did not accept verified-live")
    except Exception:
        if created_final:
            final_receipt_output.unlink(missing_ok=True)
        if created_attestation:
            attestation_output.unlink(missing_ok=True)
        raise
    return attestation


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--deployment", required=True, type=Path)
    parser.add_argument("--attestation-output", required=True, type=Path)
    parser.add_argument("--final-receipt-output", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--l2-rpc-url-env", default="METF_ATTESTATION_RPC_URL")
    parser.add_argument("--l1-rpc-url-env", default="METF_L1_RPC_URL")
    args = parser.parse_args(argv)
    try:
        attestation = verify_public_launch(
            receipt_path=args.receipt,
            deployment_path=args.deployment,
            attestation_output=args.attestation_output,
            final_receipt_output=args.final_receipt_output,
            l2_rpc_url=os.environ.get(args.l2_rpc_url_env, ""),
            l1_rpc_url=os.environ.get(args.l1_rpc_url_env, ""),
            repo_root=args.repo_root,
            expected_ci_commit=os.environ.get("GITHUB_SHA"),
        )
    except Exception as exc:
        print("public launch gate failed: {}".format(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "PASS",
                "attestation": _relative(args.attestation_output, args.repo_root.resolve(), "attestation"),
                "finalReceipt": _relative(args.final_receipt_output, args.repo_root.resolve(), "final receipt"),
                "sha256": _sha(_canonical_bytes(attestation)),
                "chainId": attestation["chainId"],
                "gitCommit": attestation["gitCommit"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
