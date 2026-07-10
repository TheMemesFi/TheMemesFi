"""Canonical admission evidence and receipt semantics."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import urlparse

from .admission import (
    EvidenceOrigin,
    GateResult,
    GateStatus,
    MANDATORY_GATES,
    decide_admission,
    evaluate_authored_evidence,
)
from .admission_input import (
    AdmissionInput,
    BASKET_4663,
    GitProvenance,
    GitSourceFacts,
    INFRASTRUCTURE_KEYS,
    InputValidationError,
    LIBRARY_KEYS,
    PROJECT_CONTRACT_KEYS,
    load_admission_input,
)
from .rpc import RpcProtocolError, keccak256_hex
from .reproduce import build_reproduce_command, evidence_output_relative
from .version import SCANNER_VERSION


HEX_32_RE = re.compile(r"^0x[0-9a-f]{64}$")
HEX_20_RE = re.compile(r"^0x[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
ZERO_HASH = "0x" + "00" * 32
ZERO_ADDRESS = "0x" + "00" * 20
TOP_LEVEL_RECEIPT_FIELDS = {
    "receiptType",
    "schemaVersion",
    "launchable",
    "chainId",
    "rpcUrl",
    "snapshotBlock",
    "snapshotBlockHash",
    "snapshotTimestamp",
    "confirmationBlock",
    "confirmationBlockHash",
    "generatedAtUtc",
    "generatedAtUtcAuthoritative",
    "gitCommit",
    "gitClean",
    "scannerVersion",
    "toolchain",
    "inputConfig",
    "deploymentReceipt",
    "deploymentSourceManifest",
    "routeCandidateManifest",
    "routeHash",
    "system",
    "rawEvidence",
    "tokens",
    "reproduceCommand",
}

SELECTOR_ROUTE_HASH = "0xd03be67d"
SELECTOR_COMPUTE_ROUTE_HASH = "0x71d336bb"
SELECTOR_ROUTES_FINALIZED = "0x6d983640"
SELECTOR_SETUP_AUTHORITY = "0x7484d738"
SELECTOR_GENESIS_ESCROW = "0xaad3052c"
SELECTOR_ZAP = "0x262d6152"
SELECTOR_BASKET = "0xedc832b3"
SELECTOR_SYSTEM_CONFIGURED = "0x4f55fef2"
SELECTOR_ROUTES = "0x726f16d8"
SELECTOR_WETH = "0x3fc8cef3"
SELECTOR_V2_ROUTER = "0xdeadbc14"
SELECTOR_V2_FACTORY = "0xb4b57c39"
SELECTOR_V3_ROUTER = "0x0dc91306"
SELECTOR_V3_FACTORY = "0x7c887c59"


class ReceiptValidationError(ValueError):
    pass


@dataclass(frozen=True)
class ContentAddressedBundleContext:
    repo_root: Path
    admission_input: AdmissionInput


def store_raw_snapshot(directory: Path, source: str, raw: bytes) -> Dict[str, Any]:
    if not isinstance(raw, bytes):
        raise TypeError("raw snapshot must be bytes")
    digest = hashlib.sha256(raw).hexdigest()
    relative = Path("raw") / (digest + ".json")
    destination = directory / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.read_bytes() != raw:
        raise RuntimeError("content-addressed raw evidence collision")
    destination.write_bytes(raw)
    return {"source": source, "file": relative.as_posix(), "sha256": digest}


def load_pinned_gate_evidence(record: Mapping[str, Any], *_args: Any, **_kwargs: Any) -> GateResult:
    """Compatibility boundary: authored files can never promote a gate to PASS."""

    return evaluate_authored_evidence(str(record.get("gate") or "unknown"), record)


def _hash(value: Any, label: str, *, nonzero: bool = False) -> str:
    if not isinstance(value, str):
        raise ReceiptValidationError("{} must be a hash".format(label))
    normalized = value.lower()
    if HEX_32_RE.fullmatch(normalized) is None:
        raise ReceiptValidationError("{} must be bytes32".format(label))
    if nonzero and normalized == ZERO_HASH:
        raise ReceiptValidationError("{} must be non-zero".format(label))
    return normalized


def _address(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ReceiptValidationError("{} must be an address".format(label))
    normalized = value.lower()
    if HEX_20_RE.fullmatch(normalized) is None:
        raise ReceiptValidationError("{} must be a 20-byte address".format(label))
    return normalized


def _artifact(value: Mapping[str, Any], label: str, with_commit: bool = False) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ReceiptValidationError("{} must be an object".format(label))
    required = {"file", "sha256"} | ({"gitCommit"} if with_commit else set())
    if set(value) != required:
        raise ReceiptValidationError("{} has unexpected fields".format(label))
    file_name = value.get("file")
    digest = value.get("sha256")
    if not isinstance(file_name, str) or not file_name or Path(file_name).is_absolute() or ".." in Path(file_name).parts:
        raise ReceiptValidationError("{} file is unsafe".format(label))
    if not isinstance(digest, str) or SHA256_RE.fullmatch(digest.lower()) is None:
        raise ReceiptValidationError("{} sha256 is invalid".format(label))
    result = {"file": file_name, "sha256": digest.lower()}
    if with_commit:
        commit = value.get("gitCommit")
        if not isinstance(commit, str) or COMMIT_RE.fullmatch(commit) is None:
            raise ReceiptValidationError("{} gitCommit is invalid".format(label))
        result["gitCommit"] = commit
    return result


def _serialize_contract_binding(value: Any, label: str) -> Dict[str, str]:
    address = (
        getattr(value, "address", None)
        if not isinstance(value, Mapping)
        else value.get("address")
    )
    codehash = (
        getattr(value, "codehash", None)
        if not isinstance(value, Mapping)
        else value.get("codehash")
    )
    return {
        "address": _address(address, "{}.address".format(label)),
        "codehash": _hash(codehash, "{}.codehash".format(label), nonzero=True),
    }


def _serialize_contract_set(value: Mapping[str, Any], keys: Sequence[str], label: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(keys):
        raise ReceiptValidationError("{} must contain the exact contract set".format(label))
    result = {}
    for key in keys:
        result[key] = _serialize_contract_binding(
            value[key], "{}.{}".format(label, key)
        )
    return result


def _serialize_route_infrastructure(value: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"weth", "v2", "v3"}:
        raise ReceiptValidationError(
            "routeInfrastructure must contain exactly weth, v2 and v3"
        )
    result: Dict[str, Any] = {
        "weth": _serialize_contract_binding(
            value["weth"], "routeInfrastructure.weth"
        )
    }
    for venue in ("v2", "v3"):
        venue_value = value[venue]
        if isinstance(venue_value, Mapping):
            if set(venue_value) != {"router", "factory"}:
                raise ReceiptValidationError(
                    "routeInfrastructure.{} must contain router and factory".format(
                        venue
                    )
                )
            router = venue_value["router"]
            factory = venue_value["factory"]
        else:
            router = getattr(venue_value, "router", None)
            factory = getattr(venue_value, "factory", None)
        result[venue] = {
            "router": _serialize_contract_binding(
                router, "routeInfrastructure.{}.router".format(venue)
            ),
            "factory": _serialize_contract_binding(
                factory, "routeInfrastructure.{}.factory".format(venue)
            ),
        }
    return result


def _resolve_repo_artifact(
    repo_root: Path, reference: Mapping[str, Any], label: str, *, with_commit: bool
) -> tuple[Dict[str, Any], Path]:
    serialized = _artifact(reference, label, with_commit=with_commit)
    root = repo_root.resolve()
    path = (root / serialized["file"]).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ReceiptValidationError("{} escapes explicit repo_root".format(label)) from exc
    if not path.is_file():
        raise ReceiptValidationError("{} file is missing".format(label))
    if hashlib.sha256(path.read_bytes()).hexdigest() != serialized["sha256"]:
        raise ReceiptValidationError("{} file SHA does not match receipt".format(label))
    return serialized, path


def _context_provenance(
    context: AdmissionInput, repo_root: Path
) -> GitProvenance:
    root = repo_root.resolve()
    try:
        input_relative = context.path.resolve().relative_to(root).as_posix()
    except ValueError as exc:
        raise ReceiptValidationError(
            "bundle context admission input is outside repo_root"
        ) from exc
    manifest = context.deployment_source_manifest
    return GitProvenance(
        commit=context.evidence_git_commit,
        clean=True,
        tracked_file_sha256={
            input_relative: context.input_sha256,
            context.deployment_receipt.file: context.deployment_receipt.sha256,
            context.route_candidate_manifest.file: context.route_candidate_manifest.sha256,
        },
        available_ancestor_commits=(context.deployment_git_commit,),
        source_facts={
            context.deployment_git_commit: GitSourceFacts(
                contracts_tree=manifest.contracts_tree,
                dependencies_lock_sha256=manifest.dependencies_lock_sha256,
                foundry_toml_sha256=manifest.foundry_toml_sha256,
            )
        },
    )


def _run_git(repo_root: Path, args: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _git_bound_provenance(
    repo_root: Path,
    evidence_commit: str,
    deployment_commit: str,
    artifact_references: Sequence[Mapping[str, Any]],
) -> GitProvenance:
    if COMMIT_RE.fullmatch(evidence_commit) is None or COMMIT_RE.fullmatch(deployment_commit) is None:
        raise ReceiptValidationError("bundle Git commits are malformed")
    exists = _run_git(repo_root, ["cat-file", "-e", "{}^{{commit}}".format(evidence_commit)])
    ancestor = _run_git(
        repo_root, ["merge-base", "--is-ancestor", deployment_commit, evidence_commit]
    )
    if exists.returncode != 0 or ancestor.returncode != 0:
        raise ReceiptValidationError("bundle commits are unavailable or not A-to-B ancestors")
    tracked: Dict[str, str] = {}
    for reference in artifact_references:
        file_name = str(reference["file"])
        blob = _run_git(repo_root, ["show", "{}:{}".format(evidence_commit, file_name)])
        if blob.returncode != 0:
            raise ReceiptValidationError("bundle artifact is not tracked at Git B")
        digest = hashlib.sha256(blob.stdout).hexdigest()
        if digest != reference["sha256"]:
            raise ReceiptValidationError("bundle artifact differs from Git B blob")
        tracked[file_name] = digest
    tree = _run_git(repo_root, ["rev-parse", "{}:contracts".format(deployment_commit)])
    dependencies = _run_git(
        repo_root, ["show", "{}:dependencies.lock.json".format(deployment_commit)]
    )
    foundry = _run_git(
        repo_root, ["show", "{}:contracts/foundry.toml".format(deployment_commit)]
    )
    if tree.returncode != 0 or dependencies.returncode != 0 or foundry.returncode != 0:
        raise ReceiptValidationError("cannot derive source facts from deployment commit A")
    return GitProvenance(
        commit=evidence_commit,
        clean=True,
        tracked_file_sha256=tracked,
        available_ancestor_commits=(deployment_commit,),
        source_facts={
            deployment_commit: GitSourceFacts(
                contracts_tree=tree.stdout.decode().strip(),
                dependencies_lock_sha256=hashlib.sha256(dependencies.stdout).hexdigest(),
                foundry_toml_sha256=hashlib.sha256(foundry.stdout).hexdigest(),
            )
        },
    )


def _load_authoritative_bundle(
    receipt: Mapping[str, Any],
    *,
    repo_root: Path,
    validated_context: Optional[AdmissionInput],
) -> AdmissionInput:
    root = repo_root.resolve()
    input_ref, input_path = _resolve_repo_artifact(
        root, receipt.get("inputConfig"), "inputConfig", with_commit=False
    )
    deployment_ref, _ = _resolve_repo_artifact(
        root,
        receipt.get("deploymentReceipt"),
        "deploymentReceipt",
        with_commit=True,
    )
    route_ref, _ = _resolve_repo_artifact(
        root,
        receipt.get("routeCandidateManifest"),
        "routeCandidateManifest",
        with_commit=False,
    )
    evidence_commit = receipt.get("gitCommit")
    if not isinstance(evidence_commit, str) or COMMIT_RE.fullmatch(evidence_commit) is None:
        raise ReceiptValidationError("receipt gitCommit B is malformed")
    if validated_context is not None:
        provenance = _context_provenance(validated_context, root)
        if evidence_commit != validated_context.evidence_git_commit:
            raise ReceiptValidationError("receipt gitCommit does not match bundle context")
    else:
        provenance = _git_bound_provenance(
            root,
            evidence_commit,
            deployment_ref["gitCommit"],
            (input_ref, deployment_ref, route_ref),
        )
    try:
        authoritative = load_admission_input(
            input_path,
            repo_root=root,
            expected_chain_id=receipt.get("chainId"),
            provenance=provenance,
        )
    except InputValidationError as exc:
        raise ReceiptValidationError(
            "authoritative admission bundle is invalid: {}".format(exc)
        ) from exc
    expected_input_ref = {
        "file": authoritative.path.relative_to(root).as_posix(),
        "sha256": authoritative.input_sha256,
    }
    expected_deployment_ref = {
        "file": authoritative.deployment_receipt.file,
        "sha256": authoritative.deployment_receipt.sha256,
        "gitCommit": authoritative.deployment_receipt.git_commit,
    }
    expected_route_ref = {
        "file": authoritative.route_candidate_manifest.file,
        "sha256": authoritative.route_candidate_manifest.sha256,
    }
    if (
        input_ref != expected_input_ref
        or deployment_ref != expected_deployment_ref
        or route_ref != expected_route_ref
    ):
        raise ReceiptValidationError(
            "receipt artifact refs do not match authoritative admission input refs"
        )
    if (
        receipt.get("chainId") != authoritative.chain_id
        or receipt.get("routeHash") != authoritative.route_hash
        or evidence_commit != authoritative.evidence_git_commit
        or _source_manifest(receipt.get("deploymentSourceManifest"))
        != _source_manifest(authoritative.deployment_source_manifest)
    ):
        raise ReceiptValidationError(
            "receipt chain/routeHash/sourceManifest does not match authoritative bundle"
        )
    return authoritative


def _validate_receipt_roles_against_bundle(
    *,
    receipt: Mapping[str, Any],
    authoritative: AdmissionInput,
    contracts: Mapping[str, Any],
    libraries: Mapping[str, Any],
    infrastructure: Mapping[str, Any],
    route_infrastructure: Mapping[str, Any],
    tokens: Sequence[Mapping[str, Any]],
) -> None:
    expected_route_infrastructure = _serialize_route_infrastructure(
        {
            "weth": authoritative.weth,
            "v2": authoritative.venue_infrastructure["v2"],
            "v3": authoritative.venue_infrastructure["v3"],
        }
    )
    if (
        contracts
        != _serialize_contract_set(
            authoritative.project_contracts, PROJECT_CONTRACT_KEYS, "contracts"
        )
        or libraries
        != _serialize_contract_set(
            authoritative.libraries, LIBRARY_KEYS, "libraries"
        )
        or infrastructure
        != _serialize_contract_set(
            authoritative.infrastructure, INFRASTRUCTURE_KEYS, "infrastructure"
        )
        or route_infrastructure != expected_route_infrastructure
    ):
        raise ReceiptValidationError(
            "receipt system roles do not match authoritative admission bundle"
        )
    for token_receipt, expected in zip(tokens, authoritative.tokens):
        expected_fields = {
            "index": expected.index,
            "symbol": expected.symbol,
            "address": expected.address,
            "decimals": expected.decimals,
            "tokenCodehash": expected.token_codehash,
            "venue": expected.venue,
            "pool": expected.pool,
            "poolCodehash": expected.pool_codehash,
            "fee": expected.fee,
            "router": expected.router,
            "routerCodehash": expected.router_codehash,
            "factory": expected.factory,
            "factoryCodehash": expected.factory_codehash,
        }
        if any(token_receipt.get(key) != value for key, value in expected_fields.items()):
            raise ReceiptValidationError(
                "receipt token roles do not match authoritative admission bundle"
            )


def _source_manifest(value: Any) -> Dict[str, str]:
    if isinstance(value, Mapping) and set(value) != {
        "gitCommit",
        "contractsTree",
        "dependenciesLockSha256",
        "foundryTomlSha256",
    }:
        raise ReceiptValidationError("deployment sourceManifest fields are not exact")
    fields = {
        "gitCommit": getattr(value, "git_commit", None) if not isinstance(value, Mapping) else value.get("gitCommit"),
        "contractsTree": getattr(value, "contracts_tree", None) if not isinstance(value, Mapping) else value.get("contractsTree"),
        "dependenciesLockSha256": (
            getattr(value, "dependencies_lock_sha256", None)
            if not isinstance(value, Mapping)
            else value.get("dependenciesLockSha256")
        ),
        "foundryTomlSha256": (
            getattr(value, "foundry_toml_sha256", None)
            if not isinstance(value, Mapping)
            else value.get("foundryTomlSha256")
        ),
    }
    if not isinstance(fields["gitCommit"], str) or COMMIT_RE.fullmatch(fields["gitCommit"]) is None:
        raise ReceiptValidationError("deployment sourceManifest gitCommit is invalid")
    if not isinstance(fields["contractsTree"], str) or re.fullmatch(r"[0-9a-f]{40,64}", fields["contractsTree"]) is None:
        raise ReceiptValidationError("deployment sourceManifest contractsTree is invalid")
    for name in ("dependenciesLockSha256", "foundryTomlSha256"):
        if not isinstance(fields[name], str) or SHA256_RE.fullmatch(fields[name]) is None:
            raise ReceiptValidationError("deployment sourceManifest {} is invalid".format(name))
    return fields


def _validate_raw_evidence(raw_evidence: Sequence[Mapping[str, Any]], block_number: int) -> Sequence[Dict[str, Any]]:
    validated = []
    seen = set()
    for reference in raw_evidence:
        if not isinstance(reference, Mapping):
            raise ReceiptValidationError("raw evidence reference must be an object")
        required = {"source", "file", "sha256", "method", "params", "blockNumber"}
        if set(reference) != required:
            raise ReceiptValidationError("raw evidence reference fields are incomplete")
        source = reference.get("source")
        file_name = reference.get("file")
        digest = reference.get("sha256")
        method = reference.get("method")
        params = reference.get("params")
        evidence_block = reference.get("blockNumber")
        if not isinstance(source, str) or not source or not isinstance(method, str) or not method:
            raise ReceiptValidationError("raw evidence source/method is missing")
        if not isinstance(params, list):
            raise ReceiptValidationError("raw evidence params are missing")
        if not isinstance(file_name, str) or not file_name or Path(file_name).is_absolute() or ".." in Path(file_name).parts:
            raise ReceiptValidationError("raw evidence file is unsafe")
        if not isinstance(digest, str) or SHA256_RE.fullmatch(digest.lower()) is None:
            raise ReceiptValidationError("raw evidence digest is malformed")
        if digest.lower() in seen:
            raise ReceiptValidationError("raw evidence digests must be unique")
        seen.add(digest.lower())
        if evidence_block is not None and evidence_block not in (block_number, block_number + 1):
            raise ReceiptValidationError("raw evidence block does not match receipt block")
        validated.append(
            {
                "source": source,
                "file": file_name,
                "sha256": digest.lower(),
                "method": method,
                "params": list(params),
                "blockNumber": evidence_block,
            }
        )
    return validated


def _strict_archive_json(raw: bytes, label: str) -> Any:
    def reject_constant(value: str) -> None:
        raise ReceiptValidationError("{} contains non-finite {}".format(label, value))

    def reject_duplicate_keys(pairs: Sequence[tuple[str, Any]]) -> Dict[str, Any]:
        value: Dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ReceiptValidationError(
                    "{} contains duplicate key {}".format(label, key)
                )
            value[key] = item
        return value

    try:
        return json.loads(
            raw,
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicate_keys,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        if isinstance(exc, ReceiptValidationError):
            raise
        raise ReceiptValidationError("{} is not valid JSON".format(label)) from exc


def _load_raw_archives(
    raw_evidence: Sequence[Mapping[str, Any]],
    block_number: int,
    evidence_root: Path,
) -> Dict[str, Dict[str, Any]]:
    references = _validate_raw_evidence(raw_evidence, block_number)
    root = evidence_root.resolve()
    if not root.is_dir():
        raise ReceiptValidationError("raw evidence root is missing")
    archives: Dict[str, Dict[str, Any]] = {}
    seen_request_ids = set()
    seen_request_hashes = set()
    for reference in references:
        digest = reference["sha256"]
        relative = Path(reference["file"])
        if relative != Path("raw") / (digest + ".json"):
            raise ReceiptValidationError("raw evidence file is not content-addressed")
        path = (root / relative).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ReceiptValidationError("raw evidence file escapes evidence root") from exc
        if not path.is_file():
            raise ReceiptValidationError("raw evidence file is missing")
        raw_archive = path.read_bytes()
        if hashlib.sha256(raw_archive).hexdigest() != digest:
            raise ReceiptValidationError("raw evidence file SHA does not match reference")
        archive = _strict_archive_json(raw_archive, "raw evidence archive")
        if not isinstance(archive, Mapping) or set(archive) != {
            "method",
            "params",
            "request",
            "requestRawBase64",
            "requestSha256",
            "response",
            "responseRawBase64",
            "responseSha256",
        }:
            raise ReceiptValidationError("raw evidence archive fields are invalid")
        method = archive.get("method")
        params = archive.get("params")
        request = archive.get("request")
        response = archive.get("response")
        if (
            method != reference["method"]
            or params != reference["params"]
            or reference["source"] != "json-rpc:{}".format(method)
        ):
            raise ReceiptValidationError("raw evidence method/params reference mismatch")
        if not isinstance(request, Mapping) or set(request) != {
            "jsonrpc",
            "id",
            "method",
            "params",
        }:
            raise ReceiptValidationError("raw evidence request fields are invalid")
        request_id = request.get("id")
        if (
            request.get("jsonrpc") != "2.0"
            or request.get("method") != method
            or request.get("params") != params
            or isinstance(request_id, bool)
            or not isinstance(request_id, int)
            or request_id <= 0
        ):
            raise ReceiptValidationError("raw evidence request does not match archive")
        if request_id in seen_request_ids:
            raise ReceiptValidationError("raw evidence request ids must be unique")
        seen_request_ids.add(request_id)
        encoded_request = archive.get("requestRawBase64")
        request_sha = archive.get("requestSha256")
        if not isinstance(encoded_request, str) or not isinstance(request_sha, str):
            raise ReceiptValidationError("raw evidence request encoding is invalid")
        try:
            request_raw = base64.b64decode(encoded_request, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ReceiptValidationError("raw evidence request base64 is invalid") from exc
        canonical_request = json.dumps(
            request, sort_keys=True, separators=(",", ":")
        ).encode()
        if (
            SHA256_RE.fullmatch(request_sha.lower()) is None
            or hashlib.sha256(request_raw).hexdigest() != request_sha.lower()
            or _strict_archive_json(request_raw, "raw JSON-RPC request") != request
            or request_raw != canonical_request
        ):
            raise ReceiptValidationError("raw JSON-RPC request does not match archive")
        if request_sha.lower() in seen_request_hashes:
            raise ReceiptValidationError("raw evidence request hashes must be unique")
        seen_request_hashes.add(request_sha.lower())
        encoded_response = archive.get("responseRawBase64")
        response_sha = archive.get("responseSha256")
        if not isinstance(encoded_response, str) or not isinstance(response_sha, str):
            raise ReceiptValidationError("raw evidence response encoding is invalid")
        try:
            response_raw = base64.b64decode(encoded_response, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ReceiptValidationError("raw evidence response base64 is invalid") from exc
        if (
            SHA256_RE.fullmatch(response_sha.lower()) is None
            or hashlib.sha256(response_raw).hexdigest() != response_sha.lower()
        ):
            raise ReceiptValidationError("raw evidence response SHA is invalid")
        parsed_response = _strict_archive_json(response_raw, "raw JSON-RPC response")
        if parsed_response != response or not isinstance(response, Mapping):
            raise ReceiptValidationError("raw JSON-RPC response does not match archive")
        if (
            response.get("jsonrpc") != "2.0"
            or response.get("id") != request_id
            or "result" not in response
            or "error" in response
        ):
            raise ReceiptValidationError("raw JSON-RPC response envelope is invalid")

        evidence_block = reference["blockNumber"]
        if method == "eth_chainId":
            if params != [] or evidence_block is not None:
                raise ReceiptValidationError("eth_chainId evidence must be unpinned")
        elif method == "eth_getBlockByNumber":
            if (
                len(params) != 2
                or params[1] is not False
                or evidence_block is None
                or params[0] != hex(evidence_block)
            ):
                raise ReceiptValidationError("block evidence tag is inconsistent")
        elif (
            evidence_block != block_number
            or not params
            or params[-1] != hex(block_number)
        ):
            raise ReceiptValidationError("state evidence is not pinned to snapshot block")
        archives[digest] = {
            "reference": reference,
            "archive": dict(archive),
            "result": response["result"],
        }
    return archives


def build_admission_receipt(
    *,
    chain_id: int,
    rpc_url: str,
    snapshot_block: int,
    snapshot_block_hash: str,
    snapshot_timestamp: int,
    confirmation_block: int,
    confirmation_block_hash: str,
    generated_at_utc: str,
    git_commit: str,
    scanner_version: str,
    toolchain: Mapping[str, str],
    input_config: Mapping[str, Any],
    deployment_receipt: Mapping[str, Any],
    deployment_source_manifest: Any,
    route_candidate_manifest: Mapping[str, Any],
    route_hash: str,
    contracts: Mapping[str, Any],
    libraries: Mapping[str, Any],
    infrastructure: Mapping[str, Any],
    route_infrastructure: Mapping[str, Any],
    runtime_evidence_sha256: Sequence[str],
    route_graph_evidence_sha256: Sequence[str],
    tokens: Sequence[Mapping[str, Any]],
    raw_evidence: Sequence[Mapping[str, Any]],
    reproduce_command: str,
    evidence_root: Path,
    bundle_context: ContentAddressedBundleContext,
) -> Dict[str, Any]:
    if chain_id <= 0 or snapshot_block <= 0 or confirmation_block != snapshot_block + 1:
        raise ReceiptValidationError("invalid chain or block identity")
    if not isinstance(rpc_url, str) or urlparse(rpc_url).scheme != "https":
        raise ReceiptValidationError("rpcUrl must be HTTPS")
    block_hash = _hash(snapshot_block_hash, "snapshotBlockHash", nonzero=True)
    confirmation_hash = _hash(confirmation_block_hash, "confirmationBlockHash", nonzero=True)
    route_hash = _hash(route_hash, "routeHash", nonzero=True)
    if snapshot_timestamp <= 0:
        raise ReceiptValidationError("snapshotTimestamp must be positive")
    if not isinstance(generated_at_utc, str) or not generated_at_utc.endswith("Z"):
        raise ReceiptValidationError("generatedAtUtc must use UTC Z")
    try:
        datetime.fromisoformat(generated_at_utc[:-1] + "+00:00")
    except ValueError as exc:
        raise ReceiptValidationError("generatedAtUtc is invalid") from exc
    if not COMMIT_RE.fullmatch(git_commit):
        raise ReceiptValidationError("gitCommit is invalid")
    if not scanner_version or not isinstance(reproduce_command, str) or not reproduce_command:
        raise ReceiptValidationError("scanner version and reproduce command are required")
    if (
        not isinstance(toolchain, Mapping)
        or set(toolchain) != {"python", "implementation"}
        or toolchain.get("python") != platform.python_version()
        or toolchain.get("implementation") != platform.python_implementation()
    ):
        raise ReceiptValidationError("toolchain is not the active scanner runtime")

    validated_raw = _validate_raw_evidence(raw_evidence, snapshot_block)
    stored_hashes = {reference["sha256"] for reference in validated_raw}
    runtime_hashes = [str(value).lower() for value in runtime_evidence_sha256]
    if (
        not runtime_hashes
        or len(set(runtime_hashes)) != len(runtime_hashes)
        or any(value not in stored_hashes for value in runtime_hashes)
    ):
        raise ReceiptValidationError("system runtime evidence is not archived")
    graph_hashes = [str(value).lower() for value in route_graph_evidence_sha256]
    if not graph_hashes or any(value not in stored_hashes for value in graph_hashes):
        raise ReceiptValidationError("route graph evidence is not archived")

    serialized_tokens = []
    if len(tokens) != 5:
        raise ReceiptValidationError("receipt must contain exactly five tokens")
    for index, token in enumerate(tokens):
        expected_symbol, expected_address = BASKET_4663[index]
        if token.get("index") != index or token.get("symbol") != expected_symbol:
            raise ReceiptValidationError("receipt basket order is invalid")
        token_address = _address(token.get("address"), "token address")
        if chain_id == 4663 and token_address != expected_address:
            raise ReceiptValidationError("receipt basket address is invalid")
        gates = token.get("gates")
        if not isinstance(gates, Mapping):
            raise ReceiptValidationError("token gates are missing")
        decision = decide_admission(gates)
        serialized = decision.to_dict()
        for gate in serialized["gates"].values():
            if gate["status"] == GateStatus.PASS.value:
                if not gate["evidenceSha256"]:
                    raise ReceiptValidationError("PASS gate must carry evidence")
                if any(digest.lower() not in stored_hashes for digest in gate["evidenceSha256"]):
                    raise ReceiptValidationError("PASS gate evidence is not archived")
        serialized_tokens.append(
            {
                "index": index,
                "symbol": expected_symbol,
                "address": token_address,
                "decimals": int(token.get("decimals")),
                "tokenCodehash": _hash(token.get("tokenCodehash"), "tokenCodehash", nonzero=True),
                "venue": token.get("venue"),
                "pool": _address(token.get("pool"), "pool"),
                "poolCodehash": _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True),
                "fee": int(token.get("fee")),
                "router": _address(token.get("router"), "router"),
                "routerCodehash": _hash(token.get("routerCodehash"), "routerCodehash", nonzero=True),
                "factory": _address(token.get("factory"), "factory"),
                "factoryCodehash": _hash(token.get("factoryCodehash"), "factoryCodehash", nonzero=True),
                "admitted": serialized["admitted"],
                "blockers": serialized["blockers"],
                "gates": serialized["gates"],
            }
        )

    serialized_deployment_receipt = _artifact(
        deployment_receipt, "deploymentReceipt", with_commit=True
    )
    serialized_source_manifest = _source_manifest(deployment_source_manifest)
    if serialized_source_manifest["gitCommit"] != serialized_deployment_receipt["gitCommit"]:
        raise ReceiptValidationError("deployment sourceManifest commit mismatch")
    receipt = {
        "receiptType": "metf.phase0.admission",
        "schemaVersion": 1,
        "launchable": all(token["admitted"] for token in serialized_tokens),
        "chainId": chain_id,
        "rpcUrl": rpc_url,
        "snapshotBlock": snapshot_block,
        "snapshotBlockHash": block_hash,
        "snapshotTimestamp": snapshot_timestamp,
        "confirmationBlock": confirmation_block,
        "confirmationBlockHash": confirmation_hash,
        "generatedAtUtc": generated_at_utc,
        "generatedAtUtcAuthoritative": False,
        "gitCommit": git_commit,
        "gitClean": True,
        "scannerVersion": scanner_version,
        "toolchain": dict(toolchain),
        "inputConfig": _artifact(input_config, "inputConfig"),
        "deploymentReceipt": serialized_deployment_receipt,
        "deploymentSourceManifest": serialized_source_manifest,
        "routeCandidateManifest": _artifact(route_candidate_manifest, "routeCandidateManifest"),
        "routeHash": route_hash,
        "system": {
            "contracts": _serialize_contract_set(contracts, PROJECT_CONTRACT_KEYS, "contracts"),
            "libraries": _serialize_contract_set(libraries, LIBRARY_KEYS, "libraries"),
            "infrastructure": _serialize_contract_set(
                infrastructure, INFRASTRUCTURE_KEYS, "infrastructure"
            ),
            "routeInfrastructure": _serialize_route_infrastructure(
                route_infrastructure
            ),
            "runtimeEvidenceSha256": runtime_hashes,
            "routeGraphEvidenceSha256": graph_hashes,
        },
        "rawEvidence": validated_raw,
        "tokens": serialized_tokens,
        "reproduceCommand": reproduce_command,
    }
    validate_receipt_semantics(
        receipt,
        evidence_root=evidence_root,
        bundle_context=bundle_context,
    )
    return receipt


def _find_rpc_archive(
    archives: Mapping[str, Mapping[str, Any]],
    method: str,
    params: Sequence[Any],
    *,
    context: str,
) -> tuple[str, Mapping[str, Any]]:
    matches = [
        (digest, record)
        for digest, record in archives.items()
        if record["reference"]["method"] == method
        and record["reference"]["params"] == list(params)
    ]
    if len(matches) != 1:
        raise ReceiptValidationError(
            "{} must contain exactly one {} archive for address".format(context, method)
        )
    return matches[0]


def _observe_runtime_binding(
    address: str,
    expected_codehash: str,
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    *,
    context: str,
) -> tuple[bool, list[str]]:
    block_tag = hex(snapshot_block)
    code_digest, code_record = _find_rpc_archive(
        archives,
        "eth_getCode",
        [address, block_tag],
        context=context,
    )
    account_digest, account_record = _find_rpc_archive(
        archives,
        "eth_getProof",
        [address, [], block_tag],
        context=context,
    )
    runtime = code_record.get("result")
    reported_account = account_record.get("result")
    matched = False
    if isinstance(runtime, str) and runtime.lower() not in ("0x", "0x0", "0x00"):
        try:
            runtime_hash = keccak256_hex(runtime).lower()
        except RpcProtocolError:
            runtime_hash = ZERO_HASH
        if isinstance(reported_account, Mapping):
            reported_address = str(reported_account.get("address") or "").lower()
            reported_hash = str(reported_account.get("codeHash") or "").lower()
            matched = (
                reported_address == address
                and HEX_32_RE.fullmatch(reported_hash) is not None
                and runtime_hash == reported_hash
                and runtime_hash == expected_codehash
            )
    return matched, [code_digest, account_digest]


def _recompute_bytecode_gate(
    token: Mapping[str, Any],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    *,
    source_build_verified: bool,
) -> tuple[str, list[str]]:
    components = (
        (
            _address(token.get("address"), "token address"),
            _hash(token.get("tokenCodehash"), "tokenCodehash", nonzero=True),
        ),
        (
            _address(token.get("pool"), "pool"),
            _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True),
        ),
        (
            _address(token.get("router"), "router"),
            _hash(token.get("routerCodehash"), "routerCodehash", nonzero=True),
        ),
        (
            _address(token.get("factory"), "factory"),
            _hash(token.get("factoryCodehash"), "factoryCodehash", nonzero=True),
        ),
    )
    evidence: list[str] = []
    all_match = True
    for address, expected_codehash in components:
        component_match, component_evidence = _observe_runtime_binding(
            address,
            expected_codehash,
            archives,
            snapshot_block,
            context="bytecode evidence",
        )
        evidence.extend(component_evidence)
        all_match = all_match and component_match
    # A matching RPC observation is necessary but not sufficient for PASS.
    return (
        (
            GateStatus.PASS.value
            if all_match and source_build_verified
            else GateStatus.UNKNOWN.value
            if all_match
            else GateStatus.FAIL.value
        ),
        list(dict.fromkeys(evidence)),
    )


def _task10_source_build_binding_verified(
    _receipt: Mapping[str, Any], _evidence_root: Path
) -> bool:
    """Extension point for Task10's data attestation; authored claims never count.

    A future implementation must independently rebuild clean commit A with the exact
    solc standard-json input/settings and reconcile links, immutables, constructor
    inputs/initcode and deployed runtime.  Until that verifier exists this function is
    intentionally incapable of returning True.
    """

    return False


def _normalize_system_graph(
    system: Mapping[str, Any],
) -> tuple[
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    list[tuple[str, Dict[str, str]]],
]:
    expected_fields = {
        "contracts",
        "libraries",
        "infrastructure",
        "routeInfrastructure",
        "runtimeEvidenceSha256",
        "routeGraphEvidenceSha256",
    }
    if not isinstance(system, Mapping) or set(system) != expected_fields:
        raise ReceiptValidationError("system graph fields are not exact")
    contracts = _serialize_contract_set(
        system.get("contracts"), PROJECT_CONTRACT_KEYS, "contracts"
    )
    libraries = _serialize_contract_set(
        system.get("libraries"), LIBRARY_KEYS, "libraries"
    )
    infrastructure = _serialize_contract_set(
        system.get("infrastructure"), INFRASTRUCTURE_KEYS, "infrastructure"
    )
    route_infrastructure = _serialize_route_infrastructure(
        system.get("routeInfrastructure")
    )
    bindings: list[tuple[str, Dict[str, str]]] = []
    bindings.extend(
        ("contracts.{}".format(key), contracts[key])
        for key in PROJECT_CONTRACT_KEYS
    )
    bindings.extend(
        ("libraries.{}".format(key), libraries[key]) for key in LIBRARY_KEYS
    )
    bindings.extend(
        ("infrastructure.{}".format(key), infrastructure[key])
        for key in INFRASTRUCTURE_KEYS
    )
    bindings.extend(
        (
            ("routeInfrastructure.weth", route_infrastructure["weth"]),
            ("routeInfrastructure.v2.router", route_infrastructure["v2"]["router"]),
            ("routeInfrastructure.v2.factory", route_infrastructure["v2"]["factory"]),
            ("routeInfrastructure.v3.router", route_infrastructure["v3"]["router"]),
            ("routeInfrastructure.v3.factory", route_infrastructure["v3"]["factory"]),
        )
    )
    owners: Dict[str, str] = {}
    for name, binding in bindings:
        previous = owners.get(binding["address"])
        if previous is not None:
            raise ReceiptValidationError(
                "system addresses must be globally unique ({} collides with {})".format(
                    name, previous
                )
            )
        owners[binding["address"]] = name
    return contracts, libraries, infrastructure, route_infrastructure, bindings


def _validate_system_runtime_archives(
    system: Mapping[str, Any],
    bindings: Sequence[tuple[str, Mapping[str, str]]],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
) -> None:
    expected_evidence: list[str] = []
    for name, binding in bindings:
        matched, evidence = _observe_runtime_binding(
            binding["address"],
            binding["codehash"],
            archives,
            snapshot_block,
            context="system runtime evidence for {}".format(name),
        )
        expected_evidence.extend(evidence)
        if not matched:
            raise ReceiptValidationError(
                "system runtime observation does not match {}".format(name)
            )
    recorded = system.get("runtimeEvidenceSha256")
    if not isinstance(recorded, list) or [str(value).lower() for value in recorded] != expected_evidence:
        raise ReceiptValidationError(
            "system runtime evidence does not match canonical address order"
        )


def _validate_receipt_token_bindings(
    tokens: Sequence[Mapping[str, Any]],
    chain_id: int,
    route_infrastructure: Mapping[str, Any],
    system_bindings: Sequence[tuple[str, Mapping[str, str]]],
) -> None:
    expected_fields = {
        "index",
        "symbol",
        "address",
        "decimals",
        "tokenCodehash",
        "venue",
        "pool",
        "poolCodehash",
        "fee",
        "router",
        "routerCodehash",
        "factory",
        "factoryCodehash",
        "admitted",
        "blockers",
        "gates",
    }
    token_addresses = []
    pool_addresses = []
    for index, token in enumerate(tokens):
        if not isinstance(token, Mapping) or set(token) != expected_fields:
            raise ReceiptValidationError("token receipt fields are not exact")
        expected_symbol, expected_address = BASKET_4663[index]
        if token.get("index") != index or token.get("symbol") != expected_symbol:
            raise ReceiptValidationError("receipt basket order is invalid")
        token_address = _address(token.get("address"), "token address")
        if chain_id == 4663 and token_address != expected_address:
            raise ReceiptValidationError("receipt basket address is invalid")
        decimals = token.get("decimals")
        fee = token.get("fee")
        venue = token.get("venue")
        if (
            isinstance(decimals, bool)
            or not isinstance(decimals, int)
            or not 0 <= decimals <= 36
            or venue not in ("v2", "v3")
            or isinstance(fee, bool)
            or not isinstance(fee, int)
            or not 0 <= fee <= (1 << 24) - 1
            or (venue == "v2" and fee != 0)
            or (venue == "v3" and fee <= 0)
        ):
            raise ReceiptValidationError("token route metadata is invalid")
        pool = _address(token.get("pool"), "token pool")
        router = _address(token.get("router"), "token router")
        factory = _address(token.get("factory"), "token factory")
        _hash(token.get("tokenCodehash"), "tokenCodehash", nonzero=True)
        _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True)
        router_codehash = _hash(
            token.get("routerCodehash"), "routerCodehash", nonzero=True
        )
        factory_codehash = _hash(
            token.get("factoryCodehash"), "factoryCodehash", nonzero=True
        )
        venue_binding = route_infrastructure[venue]
        if (
            router != venue_binding["router"]["address"]
            or router_codehash != venue_binding["router"]["codehash"]
            or factory != venue_binding["factory"]["address"]
            or factory_codehash != venue_binding["factory"]["codehash"]
        ):
            raise ReceiptValidationError(
                "token route does not match system routeInfrastructure"
            )
        token_addresses.append(token_address)
        pool_addresses.append(pool)
    if len(set(token_addresses)) != 5 or len(set(pool_addresses)) != 5:
        raise ReceiptValidationError("token and pool addresses must each be unique")
    if set(token_addresses) & set(pool_addresses):
        raise ReceiptValidationError("token and pool addresses must be disjoint")
    system_addresses = {binding["address"] for _, binding in system_bindings}
    if (set(token_addresses) | set(pool_addresses)) & system_addresses:
        raise ReceiptValidationError(
            "system addresses must not collide with token or pool addresses"
        )


def _abi_words(result: Any, count: int, label: str) -> list[str]:
    if (
        not isinstance(result, str)
        or not result.startswith("0x")
        or len(result) != 2 + 64 * count
    ):
        raise ReceiptValidationError("{} returned malformed ABI data".format(label))
    words = [
        result[2 + index * 64 : 2 + (index + 1) * 64].lower()
        for index in range(count)
    ]
    try:
        for word in words:
            int(word, 16)
    except ValueError as exc:
        raise ReceiptValidationError("{} returned malformed ABI hex".format(label)) from exc
    return words


def _abi_hash(result: Any, label: str) -> str:
    value = "0x" + _abi_words(result, 1, label)[0]
    if value == ZERO_HASH:
        raise ReceiptValidationError("{} returned zero bytes32".format(label))
    return value


def _abi_address_word(word: str, label: str, *, allow_zero: bool = False) -> str:
    if word[:24] != "0" * 24:
        raise ReceiptValidationError("{} returned non-canonical address".format(label))
    value = "0x" + word[-40:]
    if not allow_zero and value == ZERO_ADDRESS:
        raise ReceiptValidationError("{} returned zero address".format(label))
    return value


def _abi_address(result: Any, label: str, *, allow_zero: bool = False) -> str:
    return _abi_address_word(
        _abi_words(result, 1, label)[0], label, allow_zero=allow_zero
    )


def _abi_bool(result: Any, label: str) -> bool:
    value = int(_abi_words(result, 1, label)[0], 16)
    if value not in (0, 1):
        raise ReceiptValidationError("{} returned non-canonical bool".format(label))
    return bool(value)


def _abi_basket(result: Any, label: str) -> tuple[str, ...]:
    return tuple(
        _abi_address_word(word, label) for word in _abi_words(result, 5, label)
    )


def _abi_route(result: Any, label: str) -> tuple[int, str, int, str]:
    words = _abi_words(result, 4, label)
    venue = int(words[0], 16)
    fee = int(words[2], 16)
    if venue not in (1, 2):
        raise ReceiptValidationError("{} returned invalid venue".format(label))
    if fee > (1 << 24) - 1:
        raise ReceiptValidationError("{} returned non-canonical fee".format(label))
    pool_codehash = "0x" + words[3]
    if pool_codehash == ZERO_HASH:
        raise ReceiptValidationError("{} returned zero poolCodehash".format(label))
    return venue, _abi_address_word(words[1], label), fee, pool_codehash


def _recompute_route_graph(
    *,
    receipt: Mapping[str, Any],
    contracts: Mapping[str, Mapping[str, str]],
    route_infrastructure: Mapping[str, Any],
    tokens: Sequence[Mapping[str, Any]],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
) -> list[str]:
    zap = contracts["zapRouter"]["address"]
    genesis = contracts["genesisEscrow"]["address"]
    block_tag = hex(snapshot_block)
    evidence: list[str] = []

    def call(target: str, data: str, label: str) -> Any:
        digest, record = _find_rpc_archive(
            archives,
            "eth_call",
            [{"to": target, "data": data}, block_tag],
            context="route graph evidence for {}".format(label),
        )
        evidence.append(digest)
        return record["result"]

    expected_route_hash = _hash(receipt.get("routeHash"), "routeHash", nonzero=True)
    zap_stored = _abi_hash(call(zap, SELECTOR_ROUTE_HASH, "ZapRouter.routeHash"), "ZapRouter.routeHash")
    zap_computed = _abi_hash(
        call(zap, SELECTOR_COMPUTE_ROUTE_HASH, "ZapRouter.computeRouteHash"),
        "ZapRouter.computeRouteHash",
    )
    routes_finalized = _abi_bool(
        call(zap, SELECTOR_ROUTES_FINALIZED, "ZapRouter.routesFinalized"),
        "ZapRouter.routesFinalized",
    )
    zap_setup = _abi_address(
        call(zap, SELECTOR_SETUP_AUTHORITY, "ZapRouter.setupAuthority"),
        "ZapRouter.setupAuthority",
        allow_zero=True,
    )
    zap_genesis = _abi_address(
        call(zap, SELECTOR_GENESIS_ESCROW, "ZapRouter.genesisEscrow"),
        "ZapRouter.genesisEscrow",
    )
    zap_basket = _abi_basket(
        call(zap, SELECTOR_BASKET, "ZapRouter.basket"), "ZapRouter.basket"
    )
    stored_routes = []
    for index in range(5):
        label = "ZapRouter.routes({})".format(index)
        stored_routes.append(
            _abi_route(
                call(
                    zap,
                    SELECTOR_ROUTES + "{:064x}".format(index),
                    label,
                ),
                label,
            )
        )
    live_weth = _abi_address(
        call(zap, SELECTOR_WETH, "ZapRouter.weth"), "ZapRouter.weth"
    )
    live_v2_router = _abi_address(
        call(zap, SELECTOR_V2_ROUTER, "ZapRouter.v2Router"),
        "ZapRouter.v2Router",
    )
    live_v2_factory = _abi_address(
        call(zap, SELECTOR_V2_FACTORY, "ZapRouter.v2Factory"),
        "ZapRouter.v2Factory",
    )
    live_v3_router = _abi_address(
        call(zap, SELECTOR_V3_ROUTER, "ZapRouter.v3Router"),
        "ZapRouter.v3Router",
    )
    live_v3_factory = _abi_address(
        call(zap, SELECTOR_V3_FACTORY, "ZapRouter.v3Factory"),
        "ZapRouter.v3Factory",
    )
    genesis_route = _abi_hash(
        call(genesis, SELECTOR_ROUTE_HASH, "GenesisEscrow.routeHash"),
        "GenesisEscrow.routeHash",
    )
    genesis_setup = _abi_address(
        call(genesis, SELECTOR_SETUP_AUTHORITY, "GenesisEscrow.setupAuthority"),
        "GenesisEscrow.setupAuthority",
        allow_zero=True,
    )
    genesis_zap = _abi_address(
        call(genesis, SELECTOR_ZAP, "GenesisEscrow.zap"), "GenesisEscrow.zap"
    )
    genesis_basket = _abi_basket(
        call(genesis, SELECTOR_BASKET, "GenesisEscrow.basket"),
        "GenesisEscrow.basket",
    )
    system_configured = _abi_bool(
        call(genesis, SELECTOR_SYSTEM_CONFIGURED, "GenesisEscrow.systemConfigured"),
        "GenesisEscrow.systemConfigured",
    )

    expected_basket = tuple(
        _address(token.get("address"), "token address") for token in tokens
    )
    if (
        zap_stored != expected_route_hash
        or zap_computed != expected_route_hash
        or genesis_route != expected_route_hash
    ):
        raise ReceiptValidationError("live routeHash graph does not match receipt routeHash")
    if not routes_finalized or not system_configured:
        raise ReceiptValidationError("route graph is not finalized/configured")
    if zap_setup != ZERO_ADDRESS or genesis_setup != ZERO_ADDRESS:
        raise ReceiptValidationError("route graph setupAuthority is not zero")
    if zap_genesis != genesis or genesis_zap != zap:
        raise ReceiptValidationError("route graph Zap/Genesis links are not reciprocal")
    if zap_basket != expected_basket or genesis_basket != expected_basket:
        raise ReceiptValidationError("route graph baskets do not match receipt tokens")
    for index, (stored, token) in enumerate(zip(stored_routes, tokens)):
        venue = token.get("venue")
        expected = (
            1 if venue == "v2" else 2,
            _address(token.get("pool"), "token pool"),
            token.get("fee"),
            _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True),
        )
        if stored != expected:
            raise ReceiptValidationError(
                "route graph route {} does not match receipt token".format(index)
            )
    if (
        live_weth != route_infrastructure["weth"]["address"]
        or live_v2_router != route_infrastructure["v2"]["router"]["address"]
        or live_v2_factory != route_infrastructure["v2"]["factory"]["address"]
        or live_v3_router != route_infrastructure["v3"]["router"]["address"]
        or live_v3_factory != route_infrastructure["v3"]["factory"]["address"]
    ):
        raise ReceiptValidationError(
            "route graph venue infrastructure does not match receipt"
        )
    return evidence


def _matching_rpc_archives(
    archives: Mapping[str, Mapping[str, Any]], method: str, params: Sequence[Any]
) -> list[Mapping[str, Any]]:
    return [
        record
        for record in archives.values()
        if record["reference"]["method"] == method
        and record["reference"]["params"] == list(params)
    ]


def _validate_block_anchor_archives(
    receipt: Mapping[str, Any],
    archives: Mapping[str, Mapping[str, Any]],
    chain_id: int,
    snapshot_block: int,
) -> None:
    chain_records = _matching_rpc_archives(archives, "eth_chainId", [])
    if len(chain_records) != 1:
        raise ReceiptValidationError("receipt requires exactly one chain identity archive")
    try:
        observed_chain = int(chain_records[0]["result"], 16)
    except (TypeError, ValueError) as exc:
        raise ReceiptValidationError("chain identity archive is malformed") from exc
    if observed_chain != chain_id:
        raise ReceiptValidationError("chain identity archive does not match receipt")

    snapshot_records = _matching_rpc_archives(
        archives, "eth_getBlockByNumber", [hex(snapshot_block), False]
    )
    confirmation_records = _matching_rpc_archives(
        archives, "eth_getBlockByNumber", [hex(snapshot_block + 1), False]
    )
    if len(snapshot_records) != 2 or len(confirmation_records) != 1:
        raise ReceiptValidationError(
            "receipt requires two snapshot anchors and one confirmation anchor"
        )

    expected_snapshot_hash = str(receipt.get("snapshotBlockHash")).lower()
    expected_confirmation_hash = str(receipt.get("confirmationBlockHash")).lower()
    snapshot_timestamp = receipt.get("snapshotTimestamp")
    if (
        isinstance(snapshot_timestamp, bool)
        or not isinstance(snapshot_timestamp, int)
        or snapshot_timestamp <= 0
    ):
        raise ReceiptValidationError("snapshotTimestamp is invalid")
    snapshot_parent = None
    for record in snapshot_records:
        result = record["result"]
        if not isinstance(result, Mapping):
            raise ReceiptValidationError("snapshot block archive is malformed")
        try:
            observed_timestamp = int(result.get("timestamp"), 16)
        except (TypeError, ValueError) as exc:
            raise ReceiptValidationError("snapshot block timestamp is malformed") from exc
        current_parent = str(result.get("parentHash") or "").lower()
        if (
            result.get("number") != hex(snapshot_block)
            or str(result.get("hash") or "").lower() != expected_snapshot_hash
            or HEX_32_RE.fullmatch(current_parent) is None
            or observed_timestamp != snapshot_timestamp
        ):
            raise ReceiptValidationError("snapshot block archive does not match receipt")
        if snapshot_parent is not None and current_parent != snapshot_parent:
            raise ReceiptValidationError("snapshot block changed during archived scan")
        snapshot_parent = current_parent

    confirmation = confirmation_records[0]["result"]
    if not isinstance(confirmation, Mapping):
        raise ReceiptValidationError("confirmation block archive is malformed")
    try:
        confirmation_timestamp = int(confirmation.get("timestamp"), 16)
    except (TypeError, ValueError) as exc:
        raise ReceiptValidationError("confirmation block timestamp is malformed") from exc
    if (
        confirmation.get("number") != hex(snapshot_block + 1)
        or str(confirmation.get("hash") or "").lower() != expected_confirmation_hash
        or str(confirmation.get("parentHash") or "").lower() != expected_snapshot_hash
        or confirmation_timestamp < snapshot_timestamp
    ):
        raise ReceiptValidationError("confirmation block archive does not anchor snapshot")


def validate_receipt_semantics(
    receipt: Mapping[str, Any],
    *,
    evidence_root: Optional[Path] = None,
    repo_root: Optional[Path] = None,
    bundle_context: Optional[ContentAddressedBundleContext] = None,
) -> None:
    if not isinstance(receipt, Mapping):
        raise ReceiptValidationError("receipt must be an object")
    if set(receipt) != TOP_LEVEL_RECEIPT_FIELDS:
        raise ReceiptValidationError("receipt top-level fields are not exact")
    if receipt.get("receiptType") != "metf.phase0.admission" or receipt.get("schemaVersion") != 1:
        raise ReceiptValidationError("unsupported admission receipt")
    if receipt.get("gitClean") is not True:
        raise ReceiptValidationError("receipt requires clean Git provenance")
    if not isinstance(receipt.get("rpcUrl"), str) or urlparse(receipt["rpcUrl"]).scheme != "https":
        raise ReceiptValidationError("receipt rpcUrl must be HTTPS")
    chain_id = receipt.get("chainId")
    snapshot_block = receipt.get("snapshotBlock")
    confirmation_block = receipt.get("confirmationBlock")
    if (
        isinstance(chain_id, bool)
        or not isinstance(chain_id, int)
        or chain_id <= 0
        or isinstance(snapshot_block, bool)
        or not isinstance(snapshot_block, int)
        or snapshot_block <= 0
        or confirmation_block != snapshot_block + 1
    ):
        raise ReceiptValidationError("receipt chain/block identity is invalid")
    _hash(receipt.get("snapshotBlockHash"), "snapshotBlockHash", nonzero=True)
    _hash(receipt.get("confirmationBlockHash"), "confirmationBlockHash", nonzero=True)
    _hash(receipt.get("routeHash"), "routeHash", nonzero=True)
    deployment = receipt.get("deploymentReceipt")
    source_manifest = receipt.get("deploymentSourceManifest")
    if not isinstance(deployment, Mapping) or not isinstance(source_manifest, Mapping):
        raise ReceiptValidationError("deployment provenance is incomplete")
    if source_manifest.get("gitCommit") != deployment.get("gitCommit"):
        raise ReceiptValidationError("deployment sourceManifest commit mismatch")
    if bundle_context is not None and repo_root is not None:
        raise ReceiptValidationError("provide repo_root or bundle_context, not both")
    if bundle_context is not None:
        explicit_repo_root = bundle_context.repo_root.resolve()
        validated_context = bundle_context.admission_input
    elif repo_root is not None:
        explicit_repo_root = repo_root.resolve()
        validated_context = None
    else:
        raise ReceiptValidationError(
            "explicit repo_root or content-addressed bundle_context is required"
        )
    if evidence_root is None:
        raise ReceiptValidationError("raw evidence root is required")
    authoritative = _load_authoritative_bundle(
        receipt,
        repo_root=explicit_repo_root,
        validated_context=validated_context,
    )
    if receipt.get("rpcUrl") != authoritative.rpc_url:
        raise ReceiptValidationError(
            "receipt rpcUrl does not match authoritative admission rpcUrl"
        )
    if receipt.get("scannerVersion") != SCANNER_VERSION:
        raise ReceiptValidationError("receipt scanner version is not authoritative")
    expected_toolchain = {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
    }
    if receipt.get("toolchain") != expected_toolchain:
        raise ReceiptValidationError("receipt toolchain does not match active runtime")
    if receipt.get("generatedAtUtcAuthoritative") is not False:
        raise ReceiptValidationError("generatedAtUtc must be explicitly non-authoritative")
    generated_raw = receipt.get("generatedAtUtc")
    if (
        not isinstance(generated_raw, str)
        or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", generated_raw)
        is None
    ):
        raise ReceiptValidationError("generatedAtUtc must be canonical UTC seconds")
    try:
        generated_at = datetime.strptime(
            generated_raw, "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ReceiptValidationError("generatedAtUtc is invalid") from exc
    if int(generated_at.timestamp()) < receipt.get("snapshotTimestamp"):
        raise ReceiptValidationError("generatedAtUtc precedes snapshotTimestamp")
    if generated_at > datetime.now(timezone.utc) + timedelta(days=1):
        raise ReceiptValidationError("generatedAtUtc is implausibly future-dated")
    input_relative = authoritative.path.relative_to(explicit_repo_root).as_posix()
    output_relative = evidence_output_relative(
        explicit_repo_root,
        evidence_root,
        authoritative.chain_id,
        snapshot_block,
    )
    expected_reproduce_command = build_reproduce_command(
        evidence_commit=authoritative.evidence_git_commit,
        chain_id=authoritative.chain_id,
        block_number=snapshot_block,
        input_relative=input_relative,
        output_relative=output_relative,
        rpc_url=authoritative.rpc_url,
        scanner_version=SCANNER_VERSION,
        python_version=expected_toolchain["python"],
        python_implementation=expected_toolchain["implementation"],
    )
    if receipt.get("reproduceCommand") != expected_reproduce_command:
        raise ReceiptValidationError(
            "receipt reproduceCommand is not the deterministic authoritative command"
        )
    raw = receipt.get("rawEvidence")
    if not isinstance(raw, list):
        raise ReceiptValidationError("rawEvidence must be an array")
    archives = _load_raw_archives(raw, snapshot_block, evidence_root)
    _validate_block_anchor_archives(
        receipt, archives, chain_id, snapshot_block
    )
    source_build_verified = _task10_source_build_binding_verified(
        receipt, evidence_root
    )
    system = receipt.get("system")
    (
        system_contracts,
        _system_libraries,
        _system_infrastructure,
        route_infrastructure,
        system_bindings,
    ) = _normalize_system_graph(system)
    tokens = receipt.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != 5:
        raise ReceiptValidationError("receipt requires exactly five tokens")
    _validate_receipt_roles_against_bundle(
        receipt=receipt,
        authoritative=authoritative,
        contracts=system_contracts,
        libraries=_system_libraries,
        infrastructure=_system_infrastructure,
        route_infrastructure=route_infrastructure,
        tokens=tokens,
    )
    _validate_system_runtime_archives(
        system, system_bindings, archives, snapshot_block
    )
    _validate_receipt_token_bindings(
        tokens, chain_id, route_infrastructure, system_bindings
    )
    graph_hashes = system.get("routeGraphEvidenceSha256")
    if (
        not isinstance(graph_hashes, list)
        or not graph_hashes
        or any(
            not isinstance(digest, str)
            or SHA256_RE.fullmatch(digest.lower()) is None
            for digest in graph_hashes
        )
    ):
        raise ReceiptValidationError("route graph evidence is not fully archived")
    normalized_graph_hashes = [digest.lower() for digest in graph_hashes]
    expected_graph_hashes = _recompute_route_graph(
        receipt=receipt,
        contracts=system_contracts,
        route_infrastructure=route_infrastructure,
        tokens=tokens,
        archives=archives,
        snapshot_block=snapshot_block,
    )
    if normalized_graph_hashes != expected_graph_hashes:
        raise ReceiptValidationError(
            "route graph evidence does not match canonical 21-call order"
    )
    all_admitted = True
    for token in tokens:
        gates = token.get("gates")
        if not isinstance(gates, Mapping) or set(gates) != set(MANDATORY_GATES):
            raise ReceiptValidationError("receipt gates are incomplete")
        blockers = []
        expected_bytecode_status, expected_bytecode_evidence = _recompute_bytecode_gate(
            token,
            archives,
            snapshot_block,
            source_build_verified=source_build_verified,
        )
        for name in MANDATORY_GATES:
            gate = gates[name]
            if not isinstance(gate, Mapping) or set(gate) != {
                "status",
                "detail",
                "origin",
                "evidenceSha256",
            }:
                raise ReceiptValidationError("gate is malformed")
            status = gate.get("status")
            evidence = gate.get("evidenceSha256")
            origin = gate.get("origin")
            detail = gate.get("detail")
            if (
                status not in {value.value for value in GateStatus}
                or not isinstance(evidence, list)
                or not isinstance(detail, str)
                or not detail
            ):
                raise ReceiptValidationError("gate status/evidence is malformed")
            normalized_evidence = [str(digest).lower() for digest in evidence]
            if name == "bytecode":
                if normalized_evidence != expected_bytecode_evidence:
                    raise ReceiptValidationError(
                        "bytecode evidence does not exactly match address-specific RPC archives"
                    )
                if status != expected_bytecode_status:
                    raise ReceiptValidationError(
                        "bytecode status does not match recomputed RPC observations; "
                        "PASS requires a future scanner-validated Task10 build attestation"
                    )
                if origin != EvidenceOrigin.SCANNER_RPC.value:
                    raise ReceiptValidationError("bytecode origin is not scanner RPC")
            else:
                if status == GateStatus.PASS.value:
                    raise ReceiptValidationError(
                        "{} gate is not implemented and cannot PASS".format(name)
                    )
                if (
                    status != GateStatus.UNKNOWN.value
                    or origin != EvidenceOrigin.NONE.value
                    or normalized_evidence
                ):
                    raise ReceiptValidationError(
                        "{} gate must remain canonical UNKNOWN until its collector exists".format(
                            name
                        )
                    )
            if status != GateStatus.PASS.value:
                blockers.append(name)
        expected_admitted = not blockers
        if token.get("admitted") is not expected_admitted or token.get("blockers") != blockers:
            raise ReceiptValidationError("token decision semantics do not match gate statuses")
        all_admitted = all_admitted and expected_admitted
    if receipt.get("launchable") is not all_admitted:
        raise ReceiptValidationError("launchable does not match token decisions")


def write_receipt(
    path: Path,
    receipt: Mapping[str, Any],
    *,
    bundle_context: ContentAddressedBundleContext,
) -> None:
    validate_receipt_semantics(
        receipt,
        evidence_root=path.parent,
        bundle_context=bundle_context,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
    path.write_bytes(encoded)


def load_receipt_file(
    path: Path,
    *,
    evidence_root: Path,
    repo_root: Optional[Path] = None,
    bundle_context: Optional[ContentAddressedBundleContext] = None,
) -> Dict[str, Any]:
    if not path.is_file():
        raise ReceiptValidationError("admission receipt file is missing")
    payload = _strict_archive_json(path.read_bytes(), "admission receipt")
    if not isinstance(payload, Mapping):
        raise ReceiptValidationError("admission receipt must be an object")
    validate_receipt_semantics(
        payload,
        evidence_root=evidence_root,
        repo_root=repo_root,
        bundle_context=bundle_context,
    )
    return dict(payload)
