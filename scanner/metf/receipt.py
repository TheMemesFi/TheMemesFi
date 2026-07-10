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
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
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
    CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_FEE_4663,
    CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
    CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
    CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
    GitProvenance,
    GitSourceFacts,
    INFRASTRUCTURE_KEYS,
    InputValidationError,
    LIBRARY_KEYS,
    PROJECT_CONTRACT_KEYS,
    load_admission_input,
)
from .rpc import RpcProtocolError, keccak256_hex
from .receipt_trie import ReceiptTrieError, block_header_hash
from .mpt import ProofVerificationError, verify_account_proof
from .deployment_graph import (
    DeploymentGraphProofError,
    GENESIS_STORAGE_SLOTS,
    ZAP_STORAGE_SLOTS,
    verify_deployment_storage_graph,
)
from .live_collectors import (
    CollectorUnknown,
    StablePriceSource,
    TwalMeasurement,
    V3PositionProfile,
    collect_admin_code_freeze_gate,
    collect_holder_gate,
    collect_pool_age_gate,
    collect_safe_unlocked_profile,
    collect_trading_continuity_gate,
    collect_transfer_ledger,
    collect_twal_measurement,
    collect_v2_lp_inventory,
    collect_v2_lp_lock_gate,
    collect_v3_lp_lock_gate,
)
from .rpc import RpcEvidence
from .fork_replay import (
    ForkReplayError,
    forge_sha_for_platform,
    parse_forge_results,
    solc_lock_binding_for_platform,
)
from .source_rebuild import (
    SourceRebuildError,
    compiler_binding,
    detect_alternate_token_authorities,
    ensure_compiler,
    rebuild_foreign_source,
    source_compiler_version,
    verify_owner_guarded_token_semantics,
    verify_permanent_lp_locker_semantics,
    verify_safe_130_movable_semantics,
)
from .reproduce import build_reproduce_command, evidence_output_relative
from .version import SCANNER_VERSION
from .noxa_evidence import (
    NoxaEvidenceError,
    parse_noxa_locker_archive,
    parse_noxa_token_archive,
)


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
    "snapshotStateRoot",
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
    "collectorEvidence",
    "tokens",
    "reproduceCommand",
}


def _canonical_price_source(authoritative: AdmissionInput) -> StablePriceSource:
    source = authoritative.collector_infrastructure.usd_price_source
    return StablePriceSource(
        pool=source.pool.address,
        pool_codehash=source.pool.codehash,
        stable_token=source.stable_token.address,
        stable_token_codehash=source.stable_token.codehash,
        stable_implementation=source.stable_implementation.address,
        stable_implementation_codehash=source.stable_implementation.codehash,
        weth=source.weth.address,
        weth_codehash=source.weth.codehash,
        factory=source.factory.address,
        factory_codehash=source.factory.codehash,
        fee=source.fee,
        minimum_stable_reserve_raw=(
            authoritative.policy.minimum_usd_reference_stable_reserve_raw
        ),
        minimum_active_liquidity=(
            authoritative.policy.minimum_usd_reference_active_liquidity
        ),
    )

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


def store_collector_snapshot(
    directory: Path, kind: str, raw: bytes
) -> Dict[str, Any]:
    if not isinstance(kind, str) or not kind or not isinstance(raw, bytes):
        raise TypeError("collector kind/raw snapshot are required")
    digest = hashlib.sha256(raw).hexdigest()
    relative = Path("collector") / (digest + ".json")
    destination = directory / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.read_bytes() != raw:
        raise RuntimeError("content-addressed collector evidence collision")
    destination.write_bytes(raw)
    return {"kind": kind, "file": relative.as_posix(), "sha256": digest}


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


def _serialize_collector_infrastructure(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        if set(value) != {
            "v3PositionManager",
            "usdPriceSource",
            "lpCustodians",
            "v3Positions",
        }:
            raise ReceiptValidationError(
                "collectorInfrastructure fields are not exact"
            )
        position_manager = value["v3PositionManager"]
        price = value["usdPriceSource"]
        custodians = value["lpCustodians"]
        positions = value["v3Positions"]
    else:
        position_manager = getattr(value, "v3_position_manager", None)
        price = getattr(value, "usd_price_source", None)
        custodians = getattr(value, "lp_custodians", None)
        positions = getattr(value, "v3_positions", None)
    if isinstance(price, Mapping):
        if set(price) != {
            "pool",
            "stableToken",
            "stableImplementation",
            "weth",
            "factory",
            "fee",
        }:
            raise ReceiptValidationError("usdPriceSource fields are not exact")
        price_pool = price["pool"]
        stable_token = price["stableToken"]
        stable_implementation = price["stableImplementation"]
        price_weth = price["weth"]
        price_factory = price["factory"]
        price_fee = price["fee"]
    else:
        price_pool = getattr(price, "pool", None)
        stable_token = getattr(price, "stable_token", None)
        stable_implementation = getattr(price, "stable_implementation", None)
        price_weth = getattr(price, "weth", None)
        price_factory = getattr(price, "factory", None)
        price_fee = getattr(price, "fee", None)
    if (
        not isinstance(custodians, (list, tuple))
        or not custodians
        or isinstance(price_fee, bool)
        or price_fee != CANONICAL_USD_REFERENCE_FEE_4663
    ):
        raise ReceiptValidationError("collector infrastructure values are invalid")
    serialized_custodians = [
        _serialize_contract_binding(item, "lpCustodians[{}]".format(index))
        for index, item in enumerate(custodians)
    ]
    if len({item["address"] for item in serialized_custodians}) != len(
        serialized_custodians
    ):
        raise ReceiptValidationError("LP custodian bindings are duplicated")
    if not isinstance(positions, (list, tuple)) or not positions:
        raise ReceiptValidationError("v3 position hints are missing")
    serialized_positions = []
    for index, item in enumerate(positions):
        if isinstance(item, Mapping):
            if set(item) != {"tokenIndex", "custodian", "positionId"}:
                raise ReceiptValidationError("v3 position hint fields are not exact")
            token_index = item["tokenIndex"]
            custodian = item["custodian"]
            position_id = item["positionId"]
        else:
            token_index = getattr(item, "token_index", None)
            custodian = getattr(item, "custodian", None)
            position_id = getattr(item, "position_id", None)
        if (
            isinstance(token_index, bool)
            or not isinstance(token_index, int)
            or not 0 <= token_index <= 4
            or isinstance(position_id, bool)
            or not isinstance(position_id, int)
            or position_id < 0
        ):
            raise ReceiptValidationError("v3 position hint values are invalid")
        serialized_positions.append(
            {
                "tokenIndex": token_index,
                "custodian": _address(
                    custodian, "v3Positions[{}].custodian".format(index)
                ),
                "positionId": position_id,
            }
        )
    if len({item["tokenIndex"] for item in serialized_positions}) != len(
        serialized_positions
    ):
        raise ReceiptValidationError("v3 position token indexes are duplicated")
    serialized_price = {
        "pool": _serialize_contract_binding(
            price_pool, "collectorInfrastructure.usdPriceSource.pool"
        ),
        "stableToken": _serialize_contract_binding(
            stable_token,
            "collectorInfrastructure.usdPriceSource.stableToken",
        ),
        "stableImplementation": _serialize_contract_binding(
            stable_implementation,
            "collectorInfrastructure.usdPriceSource.stableImplementation",
        ),
        "weth": _serialize_contract_binding(
            price_weth, "collectorInfrastructure.usdPriceSource.weth"
        ),
        "factory": _serialize_contract_binding(
            price_factory, "collectorInfrastructure.usdPriceSource.factory"
        ),
        "fee": price_fee,
    }
    canonical_price = {
        "pool": {
            "address": CANONICAL_USD_REFERENCE_POOL_ADDRESS_4663,
            "codehash": CANONICAL_USD_REFERENCE_POOL_CODEHASH_4663,
        },
        "stableToken": {
            "address": CANONICAL_USD_REFERENCE_STABLE_ADDRESS_4663,
            "codehash": CANONICAL_USD_REFERENCE_STABLE_CODEHASH_4663,
        },
        "stableImplementation": {
            "address": CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_ADDRESS_4663,
            "codehash": CANONICAL_USD_REFERENCE_STABLE_IMPLEMENTATION_CODEHASH_4663,
        },
        "weth": {
            "address": CANONICAL_USD_REFERENCE_WETH_ADDRESS_4663,
            "codehash": CANONICAL_USD_REFERENCE_WETH_CODEHASH_4663,
        },
        "factory": {
            "address": CANONICAL_USD_REFERENCE_FACTORY_ADDRESS_4663,
            "codehash": CANONICAL_USD_REFERENCE_FACTORY_CODEHASH_4663,
        },
        "fee": CANONICAL_USD_REFERENCE_FEE_4663,
    }
    if serialized_price != canonical_price:
        raise ReceiptValidationError("canonical USD reference identity is required")
    return {
        "v3PositionManager": _serialize_contract_binding(
            position_manager, "collectorInfrastructure.v3PositionManager"
        ),
        "usdPriceSource": serialized_price,
        "lpCustodians": serialized_custodians,
        "v3Positions": serialized_positions,
    }


def _serialize_token_metrics(
    value: Any, minimum_twal_gate: Mapping[str, Any]
) -> Dict[str, Any]:
    fields = {
        "twal24hNativeWei",
        "twal24hUsdMicros",
        "twalObservationSeconds",
        "twalSampleCount",
        "twalEvidenceSha256",
    }
    if value is None:
        value = {
            "twal24hNativeWei": None,
            "twal24hUsdMicros": None,
            "twalObservationSeconds": None,
            "twalSampleCount": None,
            "twalEvidenceSha256": list(
                minimum_twal_gate.get("evidenceSha256") or []
            ),
        }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ReceiptValidationError("token metrics fields are not exact")
    evidence = value.get("twalEvidenceSha256")
    if (
        not isinstance(evidence, list)
        or len(set(evidence)) != len(evidence)
        or any(
            not isinstance(digest, str)
            or SHA256_RE.fullmatch(digest.lower()) is None
            for digest in evidence
        )
    ):
        raise ReceiptValidationError("TWAL evidence list is malformed")
    normalized_evidence = [digest.lower() for digest in evidence]
    expected_evidence = [
        str(digest).lower()
        for digest in minimum_twal_gate.get("evidenceSha256") or []
    ]
    if normalized_evidence != expected_evidence:
        raise ReceiptValidationError(
            "TWAL metrics evidence must exactly match minimum_twal gate evidence"
        )
    status = minimum_twal_gate.get("status")
    native = value.get("twal24hNativeWei")
    usd = value.get("twal24hUsdMicros")
    observation = value.get("twalObservationSeconds")
    sample_count = value.get("twalSampleCount")
    if status == GateStatus.PASS.value:
        for amount, label in (
            (native, "twal24hNativeWei"),
            (usd, "twal24hUsdMicros"),
        ):
            if (
                not isinstance(amount, str)
                or re.fullmatch(r"[1-9][0-9]*", amount) is None
            ):
                raise ReceiptValidationError("{} must be a positive decimal string".format(label))
        if (
            isinstance(observation, bool)
            or not isinstance(observation, int)
            or observation < 86_400
            or isinstance(sample_count, bool)
            or not isinstance(sample_count, int)
            or sample_count < 2
            or not normalized_evidence
        ):
            raise ReceiptValidationError("passing TWAL metrics are incomplete")
    elif any(item is not None for item in (native, usd, observation, sample_count)):
        raise ReceiptValidationError(
            "non-passing TWAL metrics must keep numeric fields null"
        )
    return {
        "twal24hNativeWei": native,
        "twal24hUsdMicros": usd,
        "twalObservationSeconds": observation,
        "twalSampleCount": sample_count,
        "twalEvidenceSha256": normalized_evidence,
    }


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
    deployment_factory: Mapping[str, Any],
    contracts: Mapping[str, Any],
    libraries: Mapping[str, Any],
    infrastructure: Mapping[str, Any],
    route_infrastructure: Mapping[str, Any],
    collector_infrastructure: Mapping[str, Any],
    tokens: Sequence[Mapping[str, Any]],
) -> None:
    expected_route_infrastructure = _serialize_route_infrastructure(
        {
            "weth": authoritative.weth,
            "v2": authoritative.venue_infrastructure["v2"],
            "v3": authoritative.venue_infrastructure["v3"],
        }
    )
    expected_collector_infrastructure = _serialize_collector_infrastructure(
        authoritative.collector_infrastructure
    )
    if (
        deployment_factory
        != _serialize_contract_binding(
            authoritative.deployment_factory, "deploymentFactory"
        )
        or contracts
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
        or collector_infrastructure != expected_collector_infrastructure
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
        if evidence_block is not None and (
            isinstance(evidence_block, bool)
            or not isinstance(evidence_block, int)
            or evidence_block < 0
            or evidence_block > block_number + 1
        ):
            raise ReceiptValidationError(
                "raw evidence block is outside the pinned snapshot boundary"
            )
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


def _validate_collector_evidence(
    collector_evidence: Sequence[Mapping[str, Any]],
) -> List[Dict[str, str]]:
    validated: List[Dict[str, str]] = []
    seen = set()
    for reference in collector_evidence:
        if not isinstance(reference, Mapping) or set(reference) != {
            "kind",
            "file",
            "sha256",
        }:
            raise ReceiptValidationError("collector evidence reference fields are invalid")
        kind = reference.get("kind")
        file_name = reference.get("file")
        digest = str(reference.get("sha256") or "").lower()
        if kind not in {
            "forge-route-roundtrip-v1",
            "foreign-source-rebuild-v1",
            "noxa-locker-semantics-v1",
            "noxa-token-semantics-v1",
        }:
            raise ReceiptValidationError("collector evidence kind is unsupported")
        if (
            not isinstance(file_name, str)
            or not file_name
            or Path(file_name).is_absolute()
            or ".." in Path(file_name).parts
            or SHA256_RE.fullmatch(digest) is None
            or digest in seen
        ):
            raise ReceiptValidationError(
                "collector evidence reference is malformed or duplicated"
            )
        seen.add(digest)
        validated.append(
            {"kind": str(kind), "file": file_name, "sha256": digest}
        )
    return validated


def _load_collector_archives(
    collector_evidence: Sequence[Mapping[str, Any]], evidence_root: Path
) -> Dict[str, Dict[str, Any]]:
    references = _validate_collector_evidence(collector_evidence)
    root = evidence_root.resolve()
    archives: Dict[str, Dict[str, Any]] = {}
    for reference in references:
        digest = reference["sha256"]
        relative = Path(reference["file"])
        if relative != Path("collector") / (digest + ".json"):
            raise ReceiptValidationError(
                "collector evidence file is not content-addressed"
            )
        path = (root / relative).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ReceiptValidationError(
                "collector evidence escapes evidence root"
            ) from exc
        if not path.is_file():
            raise ReceiptValidationError("collector evidence file is missing")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ReceiptValidationError(
                "collector evidence SHA does not match reference"
            )
        payload = _strict_archive_json(raw, "collector evidence archive")
        if (
            not isinstance(payload, Mapping)
            or payload.get("kind") != reference["kind"]
        ):
            raise ReceiptValidationError(
                "collector evidence archive kind is invalid"
            )
        archives[digest] = {
            "reference": reference,
            "payload": dict(payload),
            "raw": raw,
        }
    return archives


def _active_forge_sha256(repo_root: Path) -> str:
    try:
        return forge_sha_for_platform(repo_root / "scanner" / "forge.lock.json")
    except ForkReplayError as exc:
        raise ReceiptValidationError(str(exc)) from exc


def _validate_forge_build_metadata(
    value: Any, *, repo_root: Path
) -> None:
    fields = {
        "force",
        "noCache",
        "ephemeralOutputPaths",
        "forgeVersion",
        "forgeCommit",
        "forgeVersionOutputSha256",
        "solcBinarySha256",
        "solcVersionOutputSha256",
        "solcCanonicalLongVersion",
        "foundryTomlSha256",
        "dependenciesLockSha256",
        "testSourceSha256",
        "solcVersions",
        "solcLongVersions",
        "buildInfo",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ReceiptValidationError("Forge build metadata fields are not exact")
    if (
        value.get("force") is not True
        or value.get("noCache") is not True
        or value.get("ephemeralOutputPaths") is not True
    ):
        raise ReceiptValidationError("Forge replay was not a fresh isolated build")
    try:
        lock = _strict_archive_json(
            (repo_root / "scanner" / "forge.lock.json").read_bytes(),
            "Forge lock",
        )
    except OSError as exc:
        raise ReceiptValidationError("Forge lock is unavailable") from exc
    forge = lock.get("forge") if isinstance(lock, Mapping) else None
    if (
        not isinstance(forge, Mapping)
        or value.get("forgeVersion") != forge.get("version")
        or value.get("forgeCommit") != forge.get("commit")
    ):
        raise ReceiptValidationError("Forge build metadata tool version is invalid")
    try:
        solc = solc_lock_binding_for_platform(
            repo_root / "scanner" / "forge.lock.json"
        )
    except ForkReplayError as exc:
        raise ReceiptValidationError(str(exc)) from exc
    if (
        value.get("solcBinarySha256") != solc.sha256
        or value.get("solcCanonicalLongVersion") != solc.long_version
    ):
        raise ReceiptValidationError("Forge compiler binary binding is invalid")
    for name, path in (
        ("foundryTomlSha256", repo_root / "contracts" / "foundry.toml"),
        ("dependenciesLockSha256", repo_root / "dependencies.lock.json"),
        (
            "testSourceSha256",
            repo_root
            / "contracts"
            / "test"
            / "fork"
            / "AdmissionRoutesFork.t.sol",
        ),
    ):
        try:
            observed = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            raise ReceiptValidationError("Forge build input is unavailable") from exc
        if value.get(name) != observed:
            raise ReceiptValidationError("Forge build input hash is invalid")
    if SHA256_RE.fullmatch(str(value.get("forgeVersionOutputSha256") or "")) is None:
        raise ReceiptValidationError("Forge version-output hash is invalid")
    if SHA256_RE.fullmatch(str(value.get("solcVersionOutputSha256") or "")) is None:
        raise ReceiptValidationError("Solc version-output hash is invalid")
    versions = value.get("solcVersions")
    long_versions = value.get("solcLongVersions")
    if versions != [solc.version]:
        raise ReceiptValidationError("Forge compiler version metadata is invalid")
    if long_versions != [solc.long_version]:
        raise ReceiptValidationError("Forge compiler long-version metadata is invalid")
    records = value.get("buildInfo")
    if not isinstance(records, list) or not records:
        raise ReceiptValidationError("Forge build-info metadata is missing")
    identities = set()
    for record in records:
        if not isinstance(record, Mapping) or set(record) != {
            "file",
            "sha256",
            "bytes",
            "buildId",
            "language",
            "sourceCount",
        }:
            raise ReceiptValidationError("Forge build-info record fields are invalid")
        identity = (record.get("file"), record.get("buildId"))
        if (
            not isinstance(identity[0], str)
            or Path(identity[0]).name != identity[0]
            or not identity[0].endswith(".json")
            or not isinstance(identity[1], str)
            or not identity[1]
            or identity in identities
            or SHA256_RE.fullmatch(str(record.get("sha256") or "")) is None
            or isinstance(record.get("bytes"), bool)
            or not isinstance(record.get("bytes"), int)
            or record["bytes"] <= 0
            or record.get("language") != "Solidity"
            or isinstance(record.get("sourceCount"), bool)
            or not isinstance(record.get("sourceCount"), int)
            or record["sourceCount"] <= 0
        ):
            raise ReceiptValidationError("Forge build-info record is invalid")
        identities.add(identity)


def _recompute_forge_roundtrip_gates(
    *,
    collector_archives: Mapping[str, Mapping[str, Any]],
    receipt: Mapping[str, Any],
    authoritative: AdmissionInput,
    repo_root: Path,
    snapshot_evm_block_number: int,
) -> Mapping[str, GateResult]:
    matches = [
        (digest, record)
        for digest, record in collector_archives.items()
        if record["reference"]["kind"] == "forge-route-roundtrip-v1"
    ]
    if len(matches) != 1:
        raise ReceiptValidationError(
            "route roundtrip requires exactly one same-run Forge archive"
        )
    digest, record = matches[0]
    payload = record["payload"]
    expected_fields = {
        "kind",
        "gitCommit",
        "forgeSha256",
        "command",
        "cwd",
        "environment",
        "buildMetadata",
        "snapshotBlock",
        "snapshotBlockHash",
        "evmBlockNumber",
        "exitCode",
        "stdoutBase64",
        "stdoutSha256",
        "stderrBase64",
        "stderrSha256",
    }
    if set(payload) != expected_fields:
        raise ReceiptValidationError("Forge collector archive fields are not exact")
    expected_command = [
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
    expected_environment = {
        "FOUNDRY_PROFILE": "routes_fork",
        "RUN_ADMISSION_FORK": "true",
        "ADMISSION_BLOCK": str(receipt["snapshotBlock"]),
        "ADMISSION_BLOCK_HASH": receipt["snapshotBlockHash"],
        "ADMISSION_EVM_BLOCK_NUMBER": str(snapshot_evm_block_number),
        "MAXIMUM_ROUNDTRIP_LOSS_BPS": str(
            authoritative.policy.maximum_roundtrip_loss_bps
        ),
        "FORK_URL": receipt["rpcUrl"],
    }
    if (
        payload.get("kind") != "forge-route-roundtrip-v1"
        or payload.get("gitCommit") != receipt.get("gitCommit")
        or str(payload.get("forgeSha256") or "").lower()
        != _active_forge_sha256(repo_root)
        or payload.get("command") != expected_command
        or payload.get("cwd") != "contracts"
        or payload.get("environment") != expected_environment
        or payload.get("snapshotBlock") != receipt.get("snapshotBlock")
        or str(payload.get("snapshotBlockHash") or "").lower()
        != str(receipt.get("snapshotBlockHash") or "").lower()
        or payload.get("evmBlockNumber") != snapshot_evm_block_number
        or payload.get("exitCode") != 0
    ):
        raise ReceiptValidationError("Forge collector archive binding is invalid")
    _validate_forge_build_metadata(
        payload.get("buildMetadata"), repo_root=repo_root
    )
    decoded: Dict[str, bytes] = {}
    for stream in ("stdout", "stderr"):
        encoded = payload.get(stream + "Base64")
        expected_sha = str(payload.get(stream + "Sha256") or "").lower()
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (TypeError, binascii.Error, ValueError) as exc:
            raise ReceiptValidationError(
                "Forge {} archive base64 is invalid".format(stream)
            ) from exc
        if (
            SHA256_RE.fullmatch(expected_sha) is None
            or hashlib.sha256(raw).hexdigest() != expected_sha
        ):
            raise ReceiptValidationError(
                "Forge {} archive SHA is invalid".format(stream)
            )
        decoded[stream] = raw
    try:
        return parse_forge_results(
            decoded["stdout"],
            maximum_roundtrip_loss_bps=authoritative.policy.maximum_roundtrip_loss_bps,
            evidence_sha256=digest,
        )
    except ForkReplayError as exc:
        raise ReceiptValidationError(
            "Forge route roundtrip archive is invalid: {}".format(exc)
        ) from exc


def _replay_foreign_source_archives(
    *,
    collector_archives: Mapping[str, Mapping[str, Any]],
    rpc_archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    state_root: str,
    repo_root: Path,
) -> Mapping[str, Mapping[str, Any]]:
    expected_fields = {
        "kind",
        "address",
        "explorerUrl",
        "explorerResponseBase64",
        "explorerResponseSha256",
        "liveRuntimeHex",
        "liveRuntimeCodehash",
        "compilerVersion",
        "compilerSha256",
        "targetPath",
        "targetContract",
        "standardInputSha256",
        "compilerOutputSha256",
        "runtimeMatches",
        "exactRuntimeMatches",
        "immutableSpans",
        "immutableValues",
        "runtimeEvidenceSha256",
        "semanticKind",
        "semanticParameters",
    }
    replayed: Dict[str, Dict[str, Any]] = {}
    for digest, archive in collector_archives.items():
        if archive["reference"]["kind"] != "foreign-source-rebuild-v1":
            continue
        payload = archive["payload"]
        if set(payload) != expected_fields:
            raise ReceiptValidationError("foreign source archive fields are not exact")
        address = _address(payload.get("address"), "foreign source address")
        if address in replayed:
            raise ReceiptValidationError("foreign source address is duplicated")
        expected_url = (
            "https://robinhoodchain.blockscout.com/api"
            "?module=contract&action=getsourcecode&address={}".format(address)
        )
        if str(payload.get("explorerUrl") or "").lower() != expected_url.lower():
            raise ReceiptValidationError("foreign source explorer URL is not canonical")
        try:
            explorer_raw = base64.b64decode(
                payload.get("explorerResponseBase64"), validate=True
            )
        except (TypeError, binascii.Error, ValueError) as exc:
            raise ReceiptValidationError("foreign source response base64 is invalid") from exc
        explorer_sha = str(payload.get("explorerResponseSha256") or "").lower()
        if (
            SHA256_RE.fullmatch(explorer_sha) is None
            or hashlib.sha256(explorer_raw).hexdigest() != explorer_sha
        ):
            raise ReceiptValidationError("foreign source response SHA is invalid")
        compiler_version = payload.get("compilerVersion")
        try:
            observed_version = source_compiler_version(
                explorer_raw, expected_address=address
            )
            if compiler_version != observed_version:
                raise ReceiptValidationError(
                    "foreign source compiler version contradicts explorer response"
                )
            binding = compiler_binding(
                repo_root / "scanner" / "foreign-compilers.lock.json",
                str(compiler_version),
            )
            if str(payload.get("compilerSha256") or "").lower() != binding.sha256:
                raise ReceiptValidationError("foreign compiler binding is wrong")
            compiler = ensure_compiler(
                binding, Path.home() / ".cache" / "metf" / "foreign-solc"
            )
            runtime = payload.get("liveRuntimeHex")
            if not isinstance(runtime, str):
                raise ReceiptValidationError("foreign live runtime is malformed")
            result = rebuild_foreign_source(
                explorer_payload_raw=explorer_raw,
                live_runtime_hex=runtime,
                compiler=compiler,
                expected_compiler_sha256=binding.sha256,
                expected_address=address,
            )
        except SourceRebuildError as exc:
            raise ReceiptValidationError(
                "foreign source replay failed: {}".format(exc)
            ) from exc
        runtime_codehash = _hash(
            payload.get("liveRuntimeCodehash"),
            "foreign liveRuntimeCodehash",
            nonzero=True,
        )
        if keccak256_hex(runtime).lower() != runtime_codehash:
            raise ReceiptValidationError("foreign live runtime codehash is wrong")
        recorded_runtime_evidence = payload.get("runtimeEvidenceSha256")
        if (
            not isinstance(recorded_runtime_evidence, list)
            or len(recorded_runtime_evidence) != 2
            or len(set(recorded_runtime_evidence)) != 2
            or any(
                not isinstance(item, str) or item.lower() not in rpc_archives
                for item in recorded_runtime_evidence
            )
        ):
            raise ReceiptValidationError(
                "foreign source runtime evidence is missing or duplicated"
            )
        runtime_subset = {
            item.lower(): rpc_archives[item.lower()]
            for item in recorded_runtime_evidence
        }
        runtime_matched, state_verified, runtime_evidence = _observe_runtime_binding(
            address,
            runtime_codehash,
            runtime_subset,
            snapshot_block,
            state_root,
            context="foreign source runtime",
        )
        if (
            [item.lower() for item in recorded_runtime_evidence]
            != runtime_evidence
            or not runtime_matched
            or not state_verified
        ):
            raise ReceiptValidationError(
                "foreign source runtime is not stateRoot-bound"
            )
        expected_summary = {
            "targetPath": result.target_path,
            "targetContract": result.target_contract,
            "standardInputSha256": result.standard_input_sha256,
            "compilerOutputSha256": result.compiler_output_sha256,
            "runtimeMatches": result.runtime_matches,
            "exactRuntimeMatches": result.exact_runtime_matches,
            "immutableSpans": [list(item) for item in result.immutable_spans],
            "immutableValues": dict(result.immutable_values),
        }
        if any(payload.get(key) != value for key, value in expected_summary.items()):
            raise ReceiptValidationError("foreign source rebuild summary is forged")
        if result.runtime_matches is not True:
            raise ReceiptValidationError("foreign source runtime does not match rebuild")
        semantic_kind = payload.get("semanticKind")
        parameters = payload.get("semanticParameters")
        if not isinstance(parameters, Mapping):
            raise ReceiptValidationError("foreign source semantic parameters are malformed")
        owner_profile = None
        alternate_authorities = ()
        locker_verified = False
        semantic_parameters: Dict[str, str] = {}
        if semantic_kind == "token-admin" and not parameters:
            owner_profile = verify_owner_guarded_token_semantics(result)
            alternate_authorities = detect_alternate_token_authorities(result)
            if owner_profile is None and not alternate_authorities:
                raise ReceiptValidationError(
                    "token source has no recognized fail-closed authority profile"
                )
        elif semantic_kind == "permanent-lp-locker" and set(parameters) == {
            "positionManager",
            "feeRecipient",
        }:
            locker_verified = verify_permanent_lp_locker_semantics(
                result,
                expected_immutables={
                    str(key): str(value).lower() for key, value in parameters.items()
                },
            )
            if not locker_verified:
                raise ReceiptValidationError(
                    "LP locker source does not prove permanent custody"
                )
            semantic_parameters = {
                str(key): str(value).lower() for key, value in parameters.items()
            }
        elif semantic_kind == "safe-proxy" and set(parameters) == {"singleton"}:
            semantic_parameters = {
                "singleton": _address(
                    parameters.get("singleton"), "Safe singleton address"
                )
            }
        elif semantic_kind == "safe-singleton" and set(parameters) == {"proxy"}:
            semantic_parameters = {
                "proxy": _address(parameters.get("proxy"), "Safe proxy address")
            }
        else:
            raise ReceiptValidationError("foreign source semantic kind is invalid")
        replayed[address] = {
            "digest": digest,
            "result": result,
            "semanticKind": semantic_kind,
            "ownerProfile": owner_profile,
            "alternateAuthorities": alternate_authorities,
            "lockerVerified": locker_verified,
            "semanticParameters": semantic_parameters,
            "runtimeCodehash": runtime_codehash,
            "runtimeEvidenceSha256": tuple(runtime_evidence),
            "safeSemanticsVerified": False,
        }
    paired: set[str] = set()
    for proxy_address, proxy in replayed.items():
        if proxy.get("semanticKind") != "safe-proxy":
            continue
        singleton_address = proxy["semanticParameters"]["singleton"]
        singleton = replayed.get(singleton_address)
        if (
            singleton is None
            or singleton.get("semanticKind") != "safe-singleton"
            or singleton.get("semanticParameters", {}).get("proxy")
            != proxy_address
            or not verify_safe_130_movable_semantics(
                proxy["result"], singleton["result"]
            )
        ):
            raise ReceiptValidationError(
                "Safe proxy/singleton source pair is not canonical Safe 1.3.0"
            )
        proxy["safeSemanticsVerified"] = True
        singleton["safeSemanticsVerified"] = True
        paired.update((proxy_address, singleton_address))
    if any(
        record.get("semanticKind") == "safe-singleton" and address not in paired
        for address, record in replayed.items()
    ):
        raise ReceiptValidationError("Safe singleton source lacks its proxy pair")
    return replayed


def _replay_noxa_runtime_archives(
    *,
    collector_archives: Mapping[str, Mapping[str, Any]],
    rpc_archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    state_root: str,
) -> Mapping[str, Mapping[str, Any]]:
    locker_archives = [
        (digest, record)
        for digest, record in collector_archives.items()
        if record["reference"]["kind"] == "noxa-locker-semantics-v1"
    ]
    token_archives = [
        (digest, record)
        for digest, record in collector_archives.items()
        if record["reference"]["kind"] == "noxa-token-semantics-v1"
    ]
    if not locker_archives and not token_archives:
        return {}
    if len(locker_archives) != 1:
        raise ReceiptValidationError(
            "NOXA runtime evidence requires exactly one locker template archive"
        )

    def bind_runtime(
        address: str, codehash: str, evidence: Sequence[str], label: str
    ) -> Tuple[str, ...]:
        normalized = tuple(str(item).lower() for item in evidence)
        if any(item not in rpc_archives for item in normalized):
            raise ReceiptValidationError("{} runtime evidence is missing".format(label))
        subset = {item: rpc_archives[item] for item in normalized}
        matched, state_verified, consumed = _observe_runtime_binding(
            address,
            codehash,
            subset,
            snapshot_block,
            state_root,
            context=label,
        )
        if not matched or not state_verified or tuple(consumed) != normalized:
            raise ReceiptValidationError(
                "{} runtime is not stateRoot-bound".format(label)
            )
        return normalized

    locker_digest, locker_record = locker_archives[0]
    try:
        locker = parse_noxa_locker_archive(locker_record["raw"])
    except NoxaEvidenceError as exc:
        raise ReceiptValidationError(
            "NOXA locker semantic replay failed: {}".format(exc)
        ) from exc
    locker_runtime_evidence = bind_runtime(
        locker.locker_address,
        locker.locker_codehash,
        locker.runtime_evidence_sha256,
        "NOXA locker",
    )
    replayed: Dict[str, Dict[str, Any]] = {
        locker.locker_address: {
            "digest": locker_digest,
            "semanticKind": "noxa-locker",
            "lockerVerified": True,
            "runtimeCodehash": locker.locker_codehash,
            "runtimeEvidenceSha256": locker_runtime_evidence,
        }
    }
    for digest, record in token_archives:
        try:
            token = parse_noxa_token_archive(record["raw"])
        except NoxaEvidenceError as exc:
            raise ReceiptValidationError(
                "NOXA token semantic replay failed: {}".format(exc)
            ) from exc
        if token.locker_evidence_sha256 != locker_digest:
            raise ReceiptValidationError(
                "NOXA token archive does not reference the unique locker template"
            )
        if token.token_address in replayed:
            raise ReceiptValidationError("NOXA token runtime evidence is duplicated")
        token_runtime_evidence = bind_runtime(
            token.token_address,
            token.token_codehash,
            token.runtime_evidence_sha256,
            "NOXA token",
        )
        replayed[token.token_address] = {
            "digest": digest,
            "semanticKind": "noxa-token",
            "ownerProfile": None,
            "alternateAuthorities": (),
            "runtimeSemanticsVerified": True,
            "v3Factory": token.v3_factory,
            "lockerAddress": locker.locker_address,
            "lockerEvidenceSha256": locker_digest,
            "runtimeCodehash": token.token_codehash,
            "runtimeEvidenceSha256": token_runtime_evidence,
        }
    return replayed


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
        elif method == "eth_getLogs":
            if (
                evidence_block != block_number
                or len(params) != 1
                or not isinstance(params[0], Mapping)
            ):
                raise ReceiptValidationError("log evidence is not snapshot-bound")
            try:
                from_block = int(params[0].get("fromBlock"), 16)
                to_block = int(params[0].get("toBlock"), 16)
            except (TypeError, ValueError) as exc:
                raise ReceiptValidationError("log range is malformed") from exc
            if from_block < 0 or to_block < from_block or to_block > block_number:
                raise ReceiptValidationError("log range exceeds pinned snapshot")
        elif (
            evidence_block is None
            or not params
            or params[-1] != hex(evidence_block)
        ):
            raise ReceiptValidationError(
                "state evidence is not pinned to its declared snapshot block"
            )
        archives[digest] = {
            "reference": reference,
            "archive": dict(archive),
            "result": response["result"],
        }
    return archives


class _ReplayRpcClient:
    """Deterministic, no-network replay over already validated raw archives."""

    def __init__(
        self,
        *,
        chain_id: int,
        block_number: int,
        archives: Mapping[str, Mapping[str, Any]],
    ) -> None:
        self.chain_id = chain_id
        self.block_number = block_number
        self.block_tag = hex(block_number)
        self._records: Dict[str, List[Tuple[str, Mapping[str, Any]]]] = {}
        self._cursors: Dict[str, int] = {}
        for digest, record in archives.items():
            request = record["archive"]["request"]
            key = self._key(
                str(record["reference"]["method"]),
                record["reference"]["params"],
            )
            self._records.setdefault(key, []).append((digest, record))
        for records in self._records.values():
            records.sort(key=lambda item: int(item[1]["archive"]["request"]["id"]))
        self.consumed: List[str] = []

    @staticmethod
    def _key(method: str, params: Sequence[Any]) -> str:
        return method + "\n" + json.dumps(
            list(params), sort_keys=True, separators=(",", ":")
        )

    def _take(self, method: str, params: Sequence[Any]) -> RpcEvidence:
        key = self._key(method, params)
        records = self._records.get(key, [])
        cursor = self._cursors.get(key, 0)
        if cursor >= len(records):
            raise CollectorUnknown(
                "raw archive is missing {} {}".format(method, list(params))
            )
        digest, record = records[cursor]
        self._cursors[key] = cursor + 1
        self.consumed.append(digest)
        archive = record["archive"]
        request_raw = base64.b64decode(archive["requestRawBase64"], validate=True)
        response_raw = base64.b64decode(
            archive["responseRawBase64"], validate=True
        )
        return RpcEvidence(
            method=method,
            params=list(params),
            request=archive["request"],
            request_raw=request_raw,
            request_raw_sha256=archive["requestSha256"],
            response=archive["response"],
            result=record["result"],
            raw=response_raw,
            raw_sha256=archive["responseSha256"],
            block_number=record["reference"]["blockNumber"],
        )

    def archive(self, evidence: RpcEvidence) -> str:
        request_id = evidence.request.get("id")
        for digest in reversed(self.consumed):
            record = self._record_for_digest(digest)
            if record["archive"]["request"].get("id") == request_id:
                return digest
        raise CollectorUnknown("replayed RPC result was not consumed")

    def _record_for_digest(self, digest: str) -> Mapping[str, Any]:
        for records in self._records.values():
            for candidate_digest, record in records:
                if candidate_digest == digest:
                    return record
        raise CollectorUnknown("replay digest is unavailable")

    def eth_call(self, call: Mapping[str, Any]) -> RpcEvidence:
        return self._take("eth_call", [dict(call), self.block_tag])

    def eth_call_at(
        self, call: Mapping[str, Any], block_number: int
    ) -> RpcEvidence:
        return self._take("eth_call", [dict(call), hex(block_number)])

    def get_code_at(self, address: str, block_number: int) -> RpcEvidence:
        return self._take("eth_getCode", [address, hex(block_number)])

    def get_block_receipts(self, block_number: int) -> RpcEvidence:
        return self._take("eth_getBlockReceipts", [hex(block_number)])

    def get_storage_at(self, address: str, slot: str) -> RpcEvidence:
        return self._take(
            "eth_getStorageAt", [address, slot, self.block_tag]
        )

    def get_proof(
        self, address: str, storage_slots: Optional[List[str]] = None
    ) -> RpcEvidence:
        slots = [] if storage_slots is None else list(storage_slots)
        return self._take(
            "eth_getProof", [address, slots, self.block_tag]
        )

    def get_block(self, number: int) -> RpcEvidence:
        return self._take("eth_getBlockByNumber", [hex(number), False])

    def get_logs(
        self,
        *,
        address: str,
        from_block: int,
        to_block: int,
        topics: List[Any],
    ) -> RpcEvidence:
        return self._take(
            "eth_getLogs",
            [
                {
                    "address": address,
                    "fromBlock": hex(from_block),
                    "toBlock": hex(to_block),
                    "topics": list(topics),
                }
            ],
        )


def build_admission_receipt(
    *,
    chain_id: int,
    rpc_url: str,
    snapshot_block: int,
    snapshot_block_hash: str,
    snapshot_state_root: str,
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
    deployment_factory: Any,
    contracts: Mapping[str, Any],
    libraries: Mapping[str, Any],
    infrastructure: Mapping[str, Any],
    route_infrastructure: Mapping[str, Any],
    collector_infrastructure: Any,
    runtime_evidence_sha256: Sequence[str],
    route_graph_evidence_sha256: Sequence[str],
    tokens: Sequence[Mapping[str, Any]],
    raw_evidence: Sequence[Mapping[str, Any]],
    collector_evidence: Sequence[Mapping[str, Any]],
    reproduce_command: str,
    evidence_root: Path,
    bundle_context: ContentAddressedBundleContext,
) -> Dict[str, Any]:
    if chain_id <= 0 or snapshot_block <= 0 or confirmation_block != snapshot_block + 1:
        raise ReceiptValidationError("invalid chain or block identity")
    if not isinstance(rpc_url, str) or urlparse(rpc_url).scheme != "https":
        raise ReceiptValidationError("rpcUrl must be HTTPS")
    block_hash = _hash(snapshot_block_hash, "snapshotBlockHash", nonzero=True)
    state_root = _hash(snapshot_state_root, "snapshotStateRoot", nonzero=True)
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
    validated_collectors = _validate_collector_evidence(collector_evidence)
    raw_hashes = {reference["sha256"] for reference in validated_raw}
    stored_hashes = {
        reference["sha256"]
        for reference in tuple(validated_raw) + tuple(validated_collectors)
    }
    runtime_hashes = [str(value).lower() for value in runtime_evidence_sha256]
    if (
        not runtime_hashes
        or len(set(runtime_hashes)) != len(runtime_hashes)
        or any(value not in raw_hashes for value in runtime_hashes)
    ):
        raise ReceiptValidationError("system runtime evidence is not archived")
    graph_hashes = [str(value).lower() for value in route_graph_evidence_sha256]
    if not graph_hashes or any(value not in raw_hashes for value in graph_hashes):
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
        metrics = _serialize_token_metrics(
            token.get("metrics"), serialized["gates"]["minimum_twal"]
        )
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
                "metrics": metrics,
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
        "snapshotStateRoot": state_root,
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
            "deploymentFactory": _serialize_contract_binding(
                deployment_factory, "deploymentFactory"
            ),
            "contracts": _serialize_contract_set(contracts, PROJECT_CONTRACT_KEYS, "contracts"),
            "libraries": _serialize_contract_set(libraries, LIBRARY_KEYS, "libraries"),
            "infrastructure": _serialize_contract_set(
                infrastructure, INFRASTRUCTURE_KEYS, "infrastructure"
            ),
            "routeInfrastructure": _serialize_route_infrastructure(
                route_infrastructure
            ),
            "collectorInfrastructure": _serialize_collector_infrastructure(
                collector_infrastructure
            ),
            "runtimeEvidenceSha256": runtime_hashes,
            "routeGraphEvidenceSha256": graph_hashes,
        },
        "rawEvidence": validated_raw,
        "collectorEvidence": validated_collectors,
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
    state_root: str,
    *,
    context: str,
) -> tuple[bool, bool, list[str]]:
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
    state_proof_verified = False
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
            if matched:
                try:
                    account = verify_account_proof(
                        state_root=state_root,
                        address=address,
                        proof_result=reported_account,
                    )
                    state_proof_verified = account.code_hash == runtime_hash
                except ProofVerificationError:
                    state_proof_verified = False
    return matched, state_proof_verified, [code_digest, account_digest]


def _recompute_bytecode_gate(
    token: Mapping[str, Any],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    state_root: str,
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
    all_state_proofs = True
    for address, expected_codehash in components:
        component_match, component_state_proof, component_evidence = _observe_runtime_binding(
            address,
            expected_codehash,
            archives,
            snapshot_block,
            state_root,
            context="bytecode evidence",
        )
        evidence.extend(component_evidence)
        all_match = all_match and component_match
        all_state_proofs = all_state_proofs and component_state_proof
    # A matching RPC observation is necessary but not sufficient for PASS.
    return (
        (
            GateStatus.PASS.value
            if all_match and all_state_proofs and source_build_verified
            else GateStatus.UNKNOWN.value
            if all_match
            else GateStatus.FAIL.value
        ),
        list(dict.fromkeys(evidence)),
    )


def _external_route_source_builds_verified(
    _receipt: Mapping[str, Any], _evidence_root: Path
) -> bool:
    """Extension point for independent foreign-token/infrastructure rebuilds.

    Task10 only attests the mETF deployment graph and can never promote this
    external route gate.  A future implementation must independently rebuild
    each foreign token plus the canonical v2/v3 pool/router/factory sources,
    reconcile links/immutables/constructor inputs and bind every runtime to an
    MPT proof. Until those per-component receipts exist this is deliberately
    incapable of returning True.
    """

    return False


def _normalize_system_graph(
    system: Mapping[str, Any],
) -> tuple[
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Any],
    list[tuple[str, Dict[str, str]]],
]:
    expected_fields = {
        "deploymentFactory",
        "contracts",
        "libraries",
        "infrastructure",
        "routeInfrastructure",
        "collectorInfrastructure",
        "runtimeEvidenceSha256",
        "routeGraphEvidenceSha256",
    }
    if not isinstance(system, Mapping) or set(system) != expected_fields:
        raise ReceiptValidationError("system graph fields are not exact")
    deployment_factory = _serialize_contract_binding(
        system.get("deploymentFactory"), "deploymentFactory"
    )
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
    collector_infrastructure = _serialize_collector_infrastructure(
        system.get("collectorInfrastructure")
    )
    bindings: list[tuple[str, Dict[str, str]]] = [
        ("deploymentFactory", deployment_factory)
    ]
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
    bindings.extend(
        (
            (
                "collectorInfrastructure.v3PositionManager",
                collector_infrastructure["v3PositionManager"],
            ),
        )
    )
    bindings.extend(
        (
            "collectorInfrastructure.lpCustodians[{}]".format(index),
            binding,
        )
        for index, binding in enumerate(
            collector_infrastructure["lpCustodians"]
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
    return (
        deployment_factory,
        contracts,
        libraries,
        infrastructure,
        route_infrastructure,
        collector_infrastructure,
        bindings,
    )


def _validate_system_runtime_archives(
    system: Mapping[str, Any],
    bindings: Sequence[tuple[str, Mapping[str, str]]],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    state_root: str,
) -> None:
    expected_evidence: list[str] = []
    for name, binding in bindings:
        matched, _state_proof_verified, evidence = _observe_runtime_binding(
            binding["address"],
            binding["codehash"],
            archives,
            snapshot_block,
            state_root,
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
        "metrics",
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
        _serialize_token_metrics(
            token.get("metrics"), token.get("gates", {}).get("minimum_twal", {})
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
    infrastructure: Mapping[str, Mapping[str, str]],
    route_infrastructure: Mapping[str, Any],
    tokens: Sequence[Mapping[str, Any]],
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    state_root: str,
    expected_seed_config_hash: str,
    expected_required_founder_notional: int,
) -> list[str]:
    zap = contracts["zapRouter"]["address"]
    genesis = contracts["genesisEscrow"]["address"]
    block_tag = hex(snapshot_block)
    evidence: list[str] = []

    zap_proof_digest, zap_proof_record = _find_rpc_archive(
        archives,
        "eth_getProof",
        [zap, list(ZAP_STORAGE_SLOTS), block_tag],
        context="route graph ZapRouter storage proof",
    )
    genesis_proof_digest, genesis_proof_record = _find_rpc_archive(
        archives,
        "eth_getProof",
        [genesis, list(GENESIS_STORAGE_SLOTS), block_tag],
        context="route graph GenesisEscrow storage proof",
    )
    evidence.extend((zap_proof_digest, genesis_proof_digest))
    try:
        proven = verify_deployment_storage_graph(
            state_root=state_root,
            zap_address=zap,
            zap_codehash=contracts["zapRouter"]["codehash"],
            zap_proof=zap_proof_record["result"],
            genesis_address=genesis,
            genesis_codehash=contracts["genesisEscrow"]["codehash"],
            genesis_proof=genesis_proof_record["result"],
        )
    except (ProofVerificationError, DeploymentGraphProofError) as exc:
        raise ReceiptValidationError(
            "route graph storage proof is invalid: {}".format(exc)
        ) from exc

    def call(target: str, data: str, label: str) -> Any:
        # Getter output is a diagnostic consistency check only. Its digest is
        # deliberately excluded from the authoritative proof evidence list.
        _digest, record = _find_rpc_archive(
            archives,
            "eth_call",
            [{"to": target, "data": data}, block_tag],
            context="route graph evidence for {}".format(label),
        )
        return record["result"]

    expected_route_hash = _hash(
        receipt.get("routeHash"), "routeHash", nonzero=True
    )
    zap_stored = _abi_hash(
        call(zap, SELECTOR_ROUTE_HASH, "ZapRouter.routeHash"),
        "ZapRouter.routeHash",
    )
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
    expected_routes = tuple(
        (
            1 if token.get("venue") == "v2" else 2,
            _address(token.get("pool"), "token pool"),
            token.get("fee"),
            _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True),
        )
        for token in tokens
    )
    proven_zap_routes = tuple(
        (route.venue, route.pool, route.fee, route.pool_codehash)
        for route in proven.zap.routes
    )
    proven_genesis_routes = tuple(
        (route.venue, route.pool, route.pool_codehash)
        for route in proven.genesis.routes
    )
    expected_genesis_routes = tuple(
        (route[0], route[1], route[3]) for route in expected_routes
    )
    expected_genesis_addresses = (
        contracts["basketVault"]["address"],
        contracts["metf"]["address"],
        zap,
        contracts["feeCollector"]["address"],
        contracts["feeHook"]["address"],
        contracts["liquiditySeedEscrow"]["address"],
        contracts["liquidityLock"]["address"],
        infrastructure["positionManager"]["address"],
        route_infrastructure["weth"]["address"],
    )
    expected_genesis_codehashes = (
        contracts["basketVault"]["codehash"],
        contracts["metf"]["codehash"],
        contracts["zapRouter"]["codehash"],
        contracts["feeCollector"]["codehash"],
        contracts["feeHook"]["codehash"],
        contracts["liquiditySeedEscrow"]["codehash"],
        contracts["liquidityLock"]["codehash"],
        infrastructure["positionManager"]["codehash"],
        route_infrastructure["weth"]["codehash"],
    )
    proven_genesis_addresses = (
        proven.genesis.vault,
        proven.genesis.metf,
        proven.genesis.zap,
        proven.genesis.fee_collector,
        proven.genesis.hook,
        proven.genesis.liquidity_seed_escrow,
        proven.genesis.liquidity_lock,
        proven.genesis.position_manager,
        proven.genesis.weth,
    )
    proven_genesis_codehashes = (
        proven.genesis.vault_codehash,
        proven.genesis.metf_codehash,
        proven.genesis.zap_codehash,
        proven.genesis.fee_collector_codehash,
        proven.genesis.hook_codehash,
        proven.genesis.liquidity_seed_escrow_codehash,
        proven.genesis.liquidity_lock_codehash,
        proven.genesis.position_manager_codehash,
        proven.genesis.weth_codehash,
    )
    if (
        proven.zap.route_hash != expected_route_hash
        or proven.genesis.route_hash != expected_route_hash
        or not proven.zap.routes_finalized
        or not proven.genesis.system_configured
        or proven.zap.setup_authority != ZERO_ADDRESS
        or proven.genesis.setup_authority != ZERO_ADDRESS
        or proven.zap.basket != expected_basket
        or proven.genesis.basket != expected_basket
        or proven.genesis.expected_seed_config_hash != expected_seed_config_hash
        or proven.genesis.required_founder_notional
        != expected_required_founder_notional
        or proven_zap_routes != expected_routes
        or proven_genesis_routes != expected_genesis_routes
        or proven.genesis.has_v2_routes
        != any(route[0] == 1 for route in expected_routes)
        or proven_genesis_addresses != expected_genesis_addresses
        or proven_genesis_codehashes != expected_genesis_codehashes
    ):
        raise ReceiptValidationError(
            "stateRoot-proven route graph does not match the receipt"
        )
    if (
        zap_stored != expected_route_hash
        or zap_computed != expected_route_hash
        or genesis_route != expected_route_hash
    ):
        raise ReceiptValidationError(
            "live routeHash graph does not match receipt routeHash"
        )
    if not routes_finalized or not system_configured:
        raise ReceiptValidationError("route graph is not finalized/configured")
    if zap_setup != ZERO_ADDRESS or genesis_setup != ZERO_ADDRESS:
        raise ReceiptValidationError("route graph setupAuthority is not zero")
    if zap_genesis != genesis or genesis_zap != zap:
        raise ReceiptValidationError("route graph Zap/Genesis links are not reciprocal")
    if zap_basket != expected_basket or genesis_basket != expected_basket:
        raise ReceiptValidationError("route graph baskets do not match receipt tokens")
    for index, stored in enumerate(stored_routes):
        expected = expected_routes[index]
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
) -> int:
    def validate_header_hash(result: Mapping[str, Any], label: str) -> None:
        advertised_hash = str(result.get("hash") or "").lower()
        if HEX_32_RE.fullmatch(advertised_hash) is None:
            raise ReceiptValidationError("{} hash is malformed".format(label))
        try:
            reconstructed_hash = block_header_hash(result)
        except ReceiptTrieError as exc:
            raise ReceiptValidationError(
                "{} header cannot be reconstructed: {}".format(label, exc)
            ) from exc
        if reconstructed_hash.lower() != advertised_hash:
            raise ReceiptValidationError(
                "{} header hash does not match advertised block hash".format(label)
            )

    def parse_evm_block_number(result: Mapping[str, Any], label: str) -> int:
        raw = result.get("l1BlockNumber")
        try:
            number = int(raw, 16)
        except (TypeError, ValueError) as exc:
            raise ReceiptValidationError(
                "{} l1BlockNumber is malformed".format(label)
            ) from exc
        if number <= 0 or raw != hex(number):
            raise ReceiptValidationError(
                "{} l1BlockNumber is non-canonical".format(label)
            )
        mix_hash = str(result.get("mixHash") or "").lower()
        if (
            HEX_32_RE.fullmatch(mix_hash) is None
            or int.from_bytes(bytes.fromhex(mix_hash[2:])[8:16], "big") != number
        ):
            raise ReceiptValidationError(
                "{} l1BlockNumber contradicts Nitro mixHash".format(label)
            )
        return number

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
    expected_state_root = str(receipt.get("snapshotStateRoot")).lower()
    expected_confirmation_hash = str(receipt.get("confirmationBlockHash")).lower()
    snapshot_timestamp = receipt.get("snapshotTimestamp")
    if (
        isinstance(snapshot_timestamp, bool)
        or not isinstance(snapshot_timestamp, int)
        or snapshot_timestamp <= 0
    ):
        raise ReceiptValidationError("snapshotTimestamp is invalid")
    snapshot_parent = None
    snapshot_evm_block_number = None
    for record in snapshot_records:
        result = record["result"]
        if not isinstance(result, Mapping):
            raise ReceiptValidationError("snapshot block archive is malformed")
        validate_header_hash(result, "snapshot block")
        try:
            observed_timestamp = int(result.get("timestamp"), 16)
        except (TypeError, ValueError) as exc:
            raise ReceiptValidationError("snapshot block timestamp is malformed") from exc
        current_parent = str(result.get("parentHash") or "").lower()
        current_evm_block_number = parse_evm_block_number(result, "snapshot block")
        if (
            result.get("number") != hex(snapshot_block)
            or str(result.get("hash") or "").lower() != expected_snapshot_hash
            or str(result.get("stateRoot") or "").lower() != expected_state_root
            or HEX_32_RE.fullmatch(current_parent) is None
            or observed_timestamp != snapshot_timestamp
        ):
            raise ReceiptValidationError("snapshot block archive does not match receipt")
        if snapshot_parent is not None and current_parent != snapshot_parent:
            raise ReceiptValidationError("snapshot block changed during archived scan")
        if (
            snapshot_evm_block_number is not None
            and current_evm_block_number != snapshot_evm_block_number
        ):
            raise ReceiptValidationError(
                "snapshot EVM block number changed during archived scan"
            )
        snapshot_parent = current_parent
        snapshot_evm_block_number = current_evm_block_number

    confirmation = confirmation_records[0]["result"]
    if not isinstance(confirmation, Mapping):
        raise ReceiptValidationError("confirmation block archive is malformed")
    validate_header_hash(confirmation, "confirmation block")
    try:
        confirmation_timestamp = int(confirmation.get("timestamp"), 16)
    except (TypeError, ValueError) as exc:
        raise ReceiptValidationError("confirmation block timestamp is malformed") from exc
    confirmation_evm_block_number = parse_evm_block_number(
        confirmation, "confirmation block"
    )
    if (
        confirmation.get("number") != hex(snapshot_block + 1)
        or str(confirmation.get("hash") or "").lower() != expected_confirmation_hash
        or str(confirmation.get("parentHash") or "").lower() != expected_snapshot_hash
        or confirmation_timestamp < snapshot_timestamp
        or snapshot_evm_block_number is None
        or confirmation_evm_block_number < snapshot_evm_block_number
    ):
        raise ReceiptValidationError("confirmation block archive does not anchor snapshot")
    return snapshot_evm_block_number


def _gate_from_collector_failure(
    name: str,
    prefix: str,
    exc: Exception,
    replay: _ReplayRpcClient,
    start: int,
) -> GateResult:
    return GateResult(
        name,
        GateStatus.UNKNOWN,
        "{} collector blocked before complete verifiable evidence".format(prefix),
        tuple(replay.consumed[start:]),
        EvidenceOrigin.SCANNER_RPC,
    )


def _recompute_live_collector_gates(
    *,
    token: Mapping[str, Any],
    authoritative: AdmissionInput,
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    snapshot_state_root: str,
    snapshot_timestamp: int,
    source_records: Mapping[str, Mapping[str, Any]],
    roundtrip_gates: Optional[Mapping[str, GateResult]],
) -> Mapping[str, GateResult]:
    replay = _ReplayRpcClient(
        chain_id=authoritative.chain_id,
        block_number=snapshot_block,
        archives=archives,
    )
    expected: Dict[str, GateResult] = {}
    token_address = _address(token.get("address"), "token address")
    pool_address = _address(token.get("pool"), "pool address")

    start = len(replay.consumed)
    try:
        source = source_records.get(token_address)
        noxa_runtime_verified = bool(
            source is not None
            and source.get("semanticKind") == "noxa-token"
            and source.get("runtimeSemanticsVerified") is True
            and source.get("v3Factory")
            == _address(token.get("factory"), "token factory")
            and source.get("runtimeCodehash")
            == _hash(token.get("tokenCodehash"), "tokenCodehash", nonzero=True)
        )
        source_evidence = (
            (
                str(source.get("digest")),
                str(source.get("lockerEvidenceSha256")),
            )
            if noxa_runtime_verified
            else ((str(source.get("digest")),) if source is not None else ())
        )
        expected["admin_code_freeze"] = collect_admin_code_freeze_gate(
            replay,
            replay.archive,
            token=token_address,
            state_root=snapshot_state_root,
            owner_profile=(source or {}).get("ownerProfile"),
            alternate_authorities=(source or {}).get(
                "alternateAuthorities", ()
            ),
            source_evidence_sha256=source_evidence,
            route_replay_gate=(
                roundtrip_gates.get(str(token.get("symbol")))
                if roundtrip_gates is not None
                else None
            ),
            runtime_semantics_verified=noxa_runtime_verified,
        )
    except (CollectorUnknown, RpcProtocolError) as exc:
        expected["admin_code_freeze"] = _gate_from_collector_failure(
            "admin_code_freeze", "admin/code-freeze", exc, replay, start
        )

    start = len(replay.consumed)
    try:
        ledger = collect_transfer_ledger(
            replay,
            replay.archive,
            token=token_address,
            snapshot_block=snapshot_block,
        )
        pool_matched, pool_state_proof, pool_evidence = _observe_runtime_binding(
            pool_address,
            _hash(token.get("poolCodehash"), "poolCodehash", nonzero=True),
            archives,
            snapshot_block,
            snapshot_state_root,
            context="holder pool classification",
        )
        if not pool_matched or not pool_state_proof:
            raise CollectorUnknown(
                "route-pool classification lacks a stateRoot proof"
            )
        expected["holder_concentration"] = collect_holder_gate(
            ledger=ledger,
            max_share_bps=authoritative.policy.max_holder_share_bps,
            proven_pool=pool_address,
            pool_codehash=str(token.get("poolCodehash")).lower(),
            pool_classification_evidence_sha256=pool_evidence[1],
        )
    except (CollectorUnknown, RpcProtocolError, ReceiptValidationError) as exc:
        partial = tuple(replay.consumed[start:])
        expected["holder_concentration"] = GateResult(
            "holder_concentration",
            GateStatus.UNKNOWN,
            "holder_concentration collector blocked before complete verifiable evidence",
            partial,
            EvidenceOrigin.SCANNER_RPC,
        )

    start = len(replay.consumed)
    try:
        expected["age"] = collect_pool_age_gate(
            replay,
            replay.archive,
            token=token_address,
            pool=pool_address,
            factory=_address(token.get("factory"), "factory address"),
            venue=str(token.get("venue")),
            fee=int(token.get("fee")),
            weth=authoritative.weth.address,
            snapshot_block=snapshot_block,
            snapshot_timestamp=snapshot_timestamp,
            minimum_age_seconds=authoritative.policy.minimum_age_seconds,
        )
    except (CollectorUnknown, RpcProtocolError) as exc:
        expected["age"] = _gate_from_collector_failure(
            "age", "pool-age", exc, replay, start
        )

    start = len(replay.consumed)
    try:
        expected["trading_continuity"] = collect_trading_continuity_gate(
            replay,
            replay.archive,
            pool=pool_address,
            venue=str(token.get("venue")),
            snapshot_block=snapshot_block,
            snapshot_timestamp=snapshot_timestamp,
            minimum_days=authoritative.policy.minimum_continuity_days,
        )
    except (CollectorUnknown, RpcProtocolError) as exc:
        expected["trading_continuity"] = _gate_from_collector_failure(
            "trading_continuity", "trading-continuity", exc, replay, start
        )
    return expected


def _recompute_twal_collector(
    *,
    token: Mapping[str, Any],
    recorded_gate: Mapping[str, Any],
    authoritative: AdmissionInput,
    archives: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    snapshot_state_root: str,
    snapshot_timestamp: int,
) -> Tuple[GateResult, Optional[TwalMeasurement]]:
    recorded_evidence = recorded_gate.get("evidenceSha256")
    if not isinstance(recorded_evidence, list):
        raise ReceiptValidationError("TWAL gate evidence is malformed")
    normalized = [str(item).lower() for item in recorded_evidence]
    if len(set(normalized)) != len(normalized) or any(
        digest not in archives for digest in normalized
    ):
        raise ReceiptValidationError("TWAL gate evidence is missing or duplicated")
    subset = {digest: archives[digest] for digest in normalized}
    replay = _ReplayRpcClient(
        chain_id=authoritative.chain_id,
        block_number=snapshot_block,
        archives=subset,
    )
    try:
        measurement = collect_twal_measurement(
            replay,
            replay.archive,
            token=_address(token.get("address"), "token address"),
            pool=_address(token.get("pool"), "pool address"),
            pool_codehash=_hash(
                token.get("poolCodehash"), "pool codehash", nonzero=True
            ),
            venue=str(token.get("venue")),
            weth=authoritative.weth.address,
            price_source=_canonical_price_source(authoritative),
            snapshot_block=snapshot_block,
            state_root=snapshot_state_root,
            snapshot_timestamp=snapshot_timestamp,
            minimum_twal_usd_micros=authoritative.policy.minimum_twal_usd_micros,
            minimum_observation_seconds=authoritative.policy.minimum_twal_observation_seconds,
            maximum_sample_gap_seconds=authoritative.policy.maximum_twal_sample_gap_seconds,
        )
        return measurement.gate, measurement
    except (CollectorUnknown, RpcProtocolError):
        return (
            GateResult(
                "minimum_twal",
                GateStatus.UNKNOWN,
                "TWAL collector blocked before complete verifiable evidence",
                tuple(replay.consumed),
                EvidenceOrigin.SCANNER_RPC,
            ),
            None,
        )


def _recompute_lp_collector(
    *,
    token: Mapping[str, Any],
    recorded_gate: Mapping[str, Any],
    authoritative: AdmissionInput,
    archives: Mapping[str, Mapping[str, Any]],
    source_records: Mapping[str, Mapping[str, Any]],
    snapshot_block: int,
    snapshot_state_root: str,
) -> GateResult:
    """Replay one LP gate from only the evidence named by that gate.

    Using the gate-local subset is important: code/account observations can
    legitimately occur more than once during a scan.  Replaying over the full
    archive could consume an earlier, equivalent request and therefore produce
    a different content digest than the one the collector actually recorded.
    """

    recorded_evidence = recorded_gate.get("evidenceSha256")
    if not isinstance(recorded_evidence, list):
        raise ReceiptValidationError("LP-lock gate evidence is malformed")
    normalized = [str(item).lower() for item in recorded_evidence]
    if len(set(normalized)) != len(normalized):
        raise ReceiptValidationError("LP-lock gate evidence is duplicated")
    source_by_digest = {
        str(record.get("digest") or "").lower(): record
        for record in source_records.values()
    }
    if any(
        digest not in archives and digest not in source_by_digest
        for digest in normalized
    ):
        raise ReceiptValidationError("LP-lock gate evidence is missing")
    subset = {digest: archives[digest] for digest in normalized if digest in archives}
    replay = _ReplayRpcClient(
        chain_id=authoritative.chain_id,
        block_number=snapshot_block,
        archives=subset,
    )
    token_address = _address(token.get("address"), "token address")
    pool_address = _address(token.get("pool"), "pool address")
    price_source = _canonical_price_source(authoritative)
    try:
        if token.get("venue") == "v2":
            inventory = collect_v2_lp_inventory(
                replay,
                replay.archive,
                pool=pool_address,
                snapshot_block=snapshot_block,
                state_root=snapshot_state_root,
            )
            unlocked_profiles = []
            for proxy_address, proxy_source in source_records.items():
                if (
                    proxy_source.get("semanticKind") != "safe-proxy"
                    or proxy_source.get("safeSemanticsVerified") is not True
                    or str(proxy_source.get("digest") or "").lower()
                    not in normalized
                ):
                    continue
                singleton_address = proxy_source["semanticParameters"][
                    "singleton"
                ]
                singleton_source = source_records.get(singleton_address)
                if (
                    singleton_source is None
                    or singleton_source.get("safeSemanticsVerified") is not True
                    or str(singleton_source.get("digest") or "").lower()
                    not in normalized
                ):
                    raise ReceiptValidationError(
                        "LP gate names only one half of a Safe source pair"
                    )
                if proxy_address not in inventory.owner_accounts:
                    raise ReceiptValidationError(
                        "LP gate names a Safe that is not an LP holder"
                    )
                unlocked_profiles.append(
                    collect_safe_unlocked_profile(
                        replay,
                        replay.archive,
                        proxy=proxy_address,
                        proxy_codehash=str(proxy_source["runtimeCodehash"]),
                        singleton=singleton_address,
                        singleton_codehash=str(
                            singleton_source["runtimeCodehash"]
                        ),
                        state_root=snapshot_state_root,
                        source_semantics_verified=True,
                        source_evidence_sha256=(
                            str(proxy_source["digest"]),
                            str(singleton_source["digest"]),
                        ),
                        singleton_runtime_evidence_sha256=singleton_source[
                            "runtimeEvidenceSha256"
                        ],
                    )
                )
            return collect_v2_lp_lock_gate(
                replay,
                replay.archive,
                token=token_address,
                pool=pool_address,
                weth=authoritative.weth.address,
                price_source=price_source,
                snapshot_block=snapshot_block,
                state_root=snapshot_state_root,
                minimum_locked_usd_micros=authoritative.policy.minimum_locked_usd_micros,
                trusted_locker_codehashes=authoritative.policy.trusted_locker_codehashes,
                unlocked_contracts=tuple(unlocked_profiles),
                inventory=inventory,
            )

        token_index = token.get("index")
        hints = tuple(
            hint
            for hint in authoritative.collector_infrastructure.v3_positions
            if hint.token_index == token_index
        )
        if len(hints) != 1:
            raise CollectorUnknown("v3 position hint is missing or duplicated")
        hint = hints[0]
        custodian = next(
            (
                binding
                for binding in authoritative.collector_infrastructure.lp_custodians
                if binding.address == hint.custodian
            ),
            None,
        )
        if custodian is None:
            raise CollectorUnknown("v3 custodian binding is missing")
        source = source_records.get(custodian.address)
        verified = bool(
            source is not None
            and source.get("semanticKind")
            in {"permanent-lp-locker", "noxa-locker"}
            and source.get("lockerVerified") is True
        )
        source_digest = str((source or {}).get("digest") or "").lower()
        if verified and source_digest not in normalized:
            raise ReceiptValidationError(
                "verified LP locker source is not named by the LP gate"
            )
        profile = V3PositionProfile(
            position_id=hint.position_id,
            owner=custodian.address,
            owner_codehash=custodian.codehash,
            owner_kind="locker" if verified else "locker-candidate",
            lock_verified=verified,
            semantic_evidence_sha256=((source_digest,) if verified else ()),
        )
        trusted = set(authoritative.policy.trusted_locker_codehashes)
        if verified:
            trusted.add(custodian.codehash)
        return collect_v3_lp_lock_gate(
            replay,
            replay.archive,
            token=token_address,
            pool=pool_address,
            fee=int(token.get("fee")),
            weth=authoritative.weth.address,
            factory=_address(token.get("factory"), "factory address"),
            position_manager=authoritative.collector_infrastructure.v3_position_manager.address,
            price_source=price_source,
            snapshot_block=snapshot_block,
            state_root=snapshot_state_root,
            minimum_locked_usd_micros=authoritative.policy.minimum_locked_usd_micros,
            positions=(profile,),
            trusted_locker_codehashes=tuple(sorted(trusted)),
            complete=False,
        )
    except (CollectorUnknown, RpcProtocolError):
        return GateResult(
            "lp_lock",
            GateStatus.UNKNOWN,
            "LP-lock collector blocked before complete verifiable evidence",
            tuple(replay.consumed),
            EvidenceOrigin.SCANNER_COLLECTOR,
        )


def _assert_gate_matches_recomputation(
    name: str, recorded: Mapping[str, Any], expected: GateResult
) -> None:
    if recorded != expected.to_dict():
        raise ReceiptValidationError(
            "{} gate does not match scanner replay of raw evidence".format(name)
        )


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
    snapshot_state_root = _hash(
        receipt.get("snapshotStateRoot"), "snapshotStateRoot", nonzero=True
    )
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
    collector_raw = receipt.get("collectorEvidence")
    if not isinstance(collector_raw, list):
        raise ReceiptValidationError("collectorEvidence must be an array")
    collector_archives = _load_collector_archives(
        collector_raw, evidence_root
    )
    snapshot_evm_block_number = _validate_block_anchor_archives(
        receipt, archives, chain_id, snapshot_block
    )
    source_records = dict(_replay_foreign_source_archives(
        collector_archives=collector_archives,
        rpc_archives=archives,
        snapshot_block=snapshot_block,
        state_root=snapshot_state_root,
        repo_root=explicit_repo_root,
    ))
    noxa_records = _replay_noxa_runtime_archives(
        collector_archives=collector_archives,
        rpc_archives=archives,
        snapshot_block=snapshot_block,
        state_root=snapshot_state_root,
    )
    if set(source_records) & set(noxa_records):
        raise ReceiptValidationError(
            "one foreign contract has conflicting source and NOXA evidence"
        )
    source_records.update(noxa_records)
    source_build_verified = _external_route_source_builds_verified(
        receipt, evidence_root
    )
    system = receipt.get("system")
    (
        system_deployment_factory,
        system_contracts,
        _system_libraries,
        system_infrastructure,
        route_infrastructure,
        collector_infrastructure,
        system_bindings,
    ) = _normalize_system_graph(system)
    tokens = receipt.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != 5:
        raise ReceiptValidationError("receipt requires exactly five tokens")
    _validate_receipt_roles_against_bundle(
        receipt=receipt,
        authoritative=authoritative,
        deployment_factory=system_deployment_factory,
        contracts=system_contracts,
        libraries=_system_libraries,
        infrastructure=system_infrastructure,
        route_infrastructure=route_infrastructure,
        collector_infrastructure=collector_infrastructure,
        tokens=tokens,
    )
    _validate_system_runtime_archives(
        system, system_bindings, archives, snapshot_block, snapshot_state_root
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
        infrastructure=system_infrastructure,
        route_infrastructure=route_infrastructure,
        tokens=tokens,
        archives=archives,
        snapshot_block=snapshot_block,
        state_root=snapshot_state_root,
        expected_seed_config_hash=authoritative.seed_config_hash,
        expected_required_founder_notional=authoritative.required_founder_notional,
    )
    if normalized_graph_hashes != expected_graph_hashes:
        raise ReceiptValidationError(
            "route graph evidence does not match canonical storage-proof order"
    )
    all_admitted = True
    roundtrip_recomputed: Optional[Mapping[str, GateResult]] = None
    if any(
        record["reference"]["kind"] == "forge-route-roundtrip-v1"
        for record in collector_archives.values()
    ):
        roundtrip_recomputed = _recompute_forge_roundtrip_gates(
            collector_archives=collector_archives,
            receipt=receipt,
            authoritative=authoritative,
            repo_root=explicit_repo_root,
            snapshot_evm_block_number=snapshot_evm_block_number,
        )
    for token in tokens:
        gates = token.get("gates")
        if not isinstance(gates, Mapping) or set(gates) != set(MANDATORY_GATES):
            raise ReceiptValidationError("receipt gates are incomplete")
        blockers = []
        expected_bytecode_status, expected_bytecode_evidence = _recompute_bytecode_gate(
            token,
            archives,
            snapshot_block,
            snapshot_state_root,
            source_build_verified=source_build_verified,
        )
        collector_gate_names = {
            "admin_code_freeze",
            "holder_concentration",
            "age",
            "trading_continuity",
        }
        collector_recomputed: Optional[Mapping[str, GateResult]] = None
        if (
            isinstance(gates.get("admin_code_freeze"), Mapping)
            and gates["admin_code_freeze"].get("origin")
            in {
                EvidenceOrigin.SCANNER_RPC.value,
                EvidenceOrigin.SCANNER_COLLECTOR.value,
            }
        ) or any(
            isinstance(gates.get(name), Mapping)
            and gates[name].get("origin") == EvidenceOrigin.SCANNER_RPC.value
            for name in collector_gate_names - {"admin_code_freeze"}
        ):
            collector_recomputed = _recompute_live_collector_gates(
                token=token,
                authoritative=authoritative,
                archives=archives,
                snapshot_block=snapshot_block,
                snapshot_state_root=snapshot_state_root,
                snapshot_timestamp=receipt["snapshotTimestamp"],
                source_records=source_records,
                roundtrip_gates=roundtrip_recomputed,
            )
        twal_gate: Optional[GateResult] = None
        twal_measurement: Optional[TwalMeasurement] = None
        if (
            isinstance(gates.get("minimum_twal"), Mapping)
            and gates["minimum_twal"].get("origin")
            == EvidenceOrigin.SCANNER_RPC.value
        ):
            twal_gate, twal_measurement = _recompute_twal_collector(
                token=token,
                recorded_gate=gates["minimum_twal"],
                authoritative=authoritative,
                archives=archives,
                snapshot_block=snapshot_block,
                snapshot_state_root=snapshot_state_root,
                snapshot_timestamp=receipt["snapshotTimestamp"],
            )
        lp_gate: Optional[GateResult] = None
        if (
            isinstance(gates.get("lp_lock"), Mapping)
            and gates["lp_lock"].get("origin")
            == EvidenceOrigin.SCANNER_COLLECTOR.value
        ):
            lp_gate = _recompute_lp_collector(
                token=token,
                recorded_gate=gates["lp_lock"],
                authoritative=authoritative,
                archives=archives,
                source_records=source_records,
                snapshot_block=snapshot_block,
                snapshot_state_root=snapshot_state_root,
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
            elif name == "route_roundtrip" and roundtrip_recomputed is not None:
                expected_roundtrip = roundtrip_recomputed.get(str(token.get("symbol")))
                if expected_roundtrip is None:
                    raise ReceiptValidationError(
                        "Forge archive lacks token route roundtrip result"
                    )
                _assert_gate_matches_recomputation(
                    name, gate, expected_roundtrip
                )
            elif name == "minimum_twal" and twal_gate is not None:
                _assert_gate_matches_recomputation(name, gate, twal_gate)
            elif name == "lp_lock" and lp_gate is not None:
                _assert_gate_matches_recomputation(name, gate, lp_gate)
            else:
                if name in collector_gate_names and collector_recomputed is not None:
                    _assert_gate_matches_recomputation(
                        name, gate, collector_recomputed[name]
                    )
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
        if twal_gate is not None:
            expected_metrics = {
                "twal24hNativeWei": None,
                "twal24hUsdMicros": None,
                "twalObservationSeconds": None,
                "twalSampleCount": None,
                "twalEvidenceSha256": list(twal_gate.evidence_sha256),
            }
            if twal_gate.status is GateStatus.PASS and twal_measurement is not None:
                expected_metrics = {
                    "twal24hNativeWei": str(twal_measurement.twal24h_wei),
                    "twal24hUsdMicros": str(
                        twal_measurement.twal24h_usd_micros
                    ),
                    "twalObservationSeconds": twal_measurement.observation_seconds,
                    "twalSampleCount": twal_measurement.sample_count,
                    "twalEvidenceSha256": list(twal_gate.evidence_sha256),
                }
            if token.get("metrics") != expected_metrics:
                raise ReceiptValidationError(
                    "TWAL metrics do not match scanner replay"
                )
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
