#!/usr/bin/env python3
"""Validate one short-lived, fully content-bound Mainnet phase plan."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from json_schema import JsonSchemaError, load_json, validate_json_schema
from validate_founder_input import (
    FounderInputError,
    _file_sha256,
    _mapping,
    _reject_sentinels,
    _same_address,
    _validate_admission_receipt,
    _validate_capacity_receipt,
    _validate_deployment_receipt,
    _bind_roles_to_deployment,
    validate_founder_input,
    verify_eip191_signature,
)
from founder_phase_runtime import (
    PhaseRuntimeError,
    plan_completed_projection,
    validate_phase_runtime_receipt,
)


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA = ROOT / "config" / "founder-phase-plan.schema.json"
PREDEPLOY_REQUEST_SCHEMA = (
    ROOT / "scanner" / "schema" / "predeploy-operational-reserve-request.schema.json"
)
PREDEPLOY_RECEIPT_SCHEMA = (
    ROOT / "scanner" / "schema" / "predeploy-operational-reserve.schema.json"
)
PLAN_DIGEST_DOMAIN = b"mETF Phase-0 Mainnet Phase Plan v1"
AUTHORIZATION_DIGEST_DOMAIN = b"mETF Phase-0 Founder Phase Authorization v1"
MAX_PHASE_LIFETIME_SECONDS = 3_600
EXPECTED_EVIDENCE = {
    "DEPLOYMENT": ("predeployReserveRequest", "predeployReserve", "phaseRuntime"),
    "OPEN": ("admissionReceipt", "capacityReceipt", "phaseRuntime"),
    "COMMIT": ("admissionReceipt", "capacityReceipt", "phaseRuntime"),
    "TRANCHE": ("admissionReceipt", "capacityReceipt", "phaseRuntime"),
    "SEED": ("admissionReceipt", "capacityReceipt", "phaseRuntime"),
}
EXPECTED_TRANSACTION_IDS = {
    "DEPLOYMENT": tuple("D{:02d}".format(index) for index in range(1, 25)),
    "OPEN": ("L01", "L02"),
    "COMMIT": ("L03S", "L03E", "L03"),
    "SEED": ("L04",),
}
DEPLOYMENT_ACTIONS = (
    "deploy:deploymentFactory",
    "deploy:genesisSystemValidation",
    "deploy:genesisVerification",
    "deploy:liquiditySeedValidation",
    "deploy:genesisEscrow",
    "deploy:liquiditySeedEscrow",
    "deploy:metf",
    "deploy:basketVault",
    "deploy:feeCollector",
    "deploy:zapRouter",
    "deploy:feeHook",
    "setup:setRoute:0",
    "setup:setRoute:1",
    "setup:setRoute:2",
    "setup:setRoute:3",
    "setup:setRoute:4",
    "setup:commitSeedConfig",
    "setup:configureGenesis",
    "setup:configureVault",
    "setup:configureSeed",
    "setup:configureFeeSources",
    "setup:finalizeFeeSources",
    "setup:finalizeRoutes",
    "finalize:sealFactory",
)


class FounderPhaseError(ValueError):
    pass


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _utc(value: Any, label: str) -> int:
    if not isinstance(value, str):
        raise FounderPhaseError("{} must be UTC text".format(label))
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise FounderPhaseError("{} is not exact UTC".format(label)) from exc
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise FounderPhaseError("{} is not canonical UTC".format(label))
    return int(parsed.timestamp())


def phase_plan_digest(plan: Mapping[str, Any]) -> str:
    unsigned = dict(plan)
    unsigned.pop("planDigest", None)
    unsigned.pop("authorization", None)
    return "0x" + hashlib.sha256(
        PLAN_DIGEST_DOMAIN + b"\x00" + _canonical_bytes(unsigned)
    ).hexdigest()


def phase_authorization_digest(plan: Mapping[str, Any]) -> str:
    authorization = _mapping(plan.get("authorization"), "authorization")
    payload = {
        "planDigest": plan.get("planDigest"),
        "phase": plan.get("phase"),
        "phaseInstance": plan.get("phaseInstance"),
        "expiresAt": plan.get("expiresAt"),
        "signedAt": authorization.get("signedAt"),
        "signer": authorization.get("signer"),
        "signatureType": authorization.get("signatureType"),
    }
    return "0x" + hashlib.sha256(
        AUTHORIZATION_DIGEST_DOMAIN + b"\x00" + _canonical_bytes(payload)
    ).hexdigest()


def calldata_sha256(data: Any) -> str:
    if not isinstance(data, str) or not data.startswith("0x") or len(data) % 2 != 0:
        raise FounderPhaseError("transaction calldata is malformed")
    try:
        raw = bytes.fromhex(data[2:])
    except ValueError as exc:
        raise FounderPhaseError("transaction calldata is malformed") from exc
    return hashlib.sha256(raw).hexdigest()


def _expected_instance(phase: Any, instance: Any) -> bool:
    if phase in {"DEPLOYMENT", "OPEN", "COMMIT", "SEED"}:
        return instance == phase
    return phase == "TRANCHE" and isinstance(instance, str) and instance in {
        "TRANCHE_{:02d}".format(index) for index in range(1, 11)
    }


def _expected_transaction_ids(plan: Mapping[str, Any]) -> Tuple[str, ...]:
    phase = str(plan.get("phase"))
    if phase == "TRANCHE" and plan.get("executionMode") == "EXPIRE_COMMITMENT":
        suffix = str(plan.get("phaseInstance")).rsplit("_", 1)[-1]
        return ("T{}X".format(suffix),)
    if phase != "TRANCHE":
        return EXPECTED_TRANSACTION_IDS.get(phase, ())
    instance = str(plan.get("phaseInstance"))
    suffix = instance.rsplit("_", 1)[-1]
    return ("T{}C".format(suffix), "T{}E".format(suffix))


def validate_phase_transaction_contract(
    plan: Mapping[str, Any], roles: Mapping[str, Any]
) -> None:
    phase = plan.get("phase")
    instance = plan.get("phaseInstance")
    if not _expected_instance(phase, instance):
        raise FounderPhaseError("phase and phaseInstance do not match")
    transactions = plan.get("transactions")
    if not isinstance(transactions, list):
        raise FounderPhaseError("phase transactions are missing")
    completed = plan.get("completedPrefix")
    if not isinstance(completed, list):
        raise FounderPhaseError("phase completedPrefix is missing")
    expected_ids = _expected_transaction_ids(plan)
    if plan.get("executionMode") == "EXPIRE_COMMITMENT":
        if phase != "TRANCHE" or completed:
            raise FounderPhaseError("commitment-expiry mode is only valid without a prefix")
        remaining_ids = expected_ids
    else:
        full_ids = _expected_transaction_ids({**dict(plan), "executionMode": "NORMAL"})
        completed_ids = tuple(
            item.get("id") for item in completed if isinstance(item, Mapping)
        )
        if completed_ids != full_ids[: len(completed_ids)] or len(completed_ids) >= len(full_ids):
            raise FounderPhaseError("completed transactions are not a strict phase prefix")
        remaining_ids = full_ids[len(completed_ids) :]
    ids = tuple(item.get("id") for item in transactions if isinstance(item, Mapping))
    if ids != remaining_ids or tuple(item.get("sequence") for item in transactions) != tuple(
        range(1, len(remaining_ids) + 1)
    ):
        raise FounderPhaseError("phase transaction order is not exact")

    evidence_hashes = [item.get("sha256") for item in plan.get("evidence", [])]
    signer_nonces: Dict[str, int] = {}
    for index, raw in enumerate(transactions):
        tx = _mapping(raw, "transaction {}".format(index + 1))
        if tx.get("chainId") != 4663:
            raise FounderPhaseError("transaction chainId is not Mainnet 4663")
        role = tx.get("signerRole")
        if role != "relayer":
            if role not in roles or not _same_address(tx.get("signer"), roles.get(role)):
                raise FounderPhaseError("transaction signer does not match role {}".format(role))
        signer_key = str(tx.get("signer")).lower()
        nonce = tx.get("nonce")
        if signer_key in signer_nonces and nonce != signer_nonces[signer_key] + 1:
            raise FounderPhaseError("transaction nonces are not contiguous per signer")
        signer_nonces[signer_key] = nonce
        if tx.get("calldataSha256") != calldata_sha256(tx.get("data")):
            raise FounderPhaseError("transaction calldata hash mismatch")
        if tx.get("evidenceSha256") != evidence_hashes:
            raise FounderPhaseError("transaction evidence hash order is not exact")
        if tx.get("id") == "D01":
            if tx.get("to") is not None:
                raise FounderPhaseError("D01 must be the exact EOA-CREATE transaction")
        elif tx.get("to") is None:
            raise FounderPhaseError("only D01 may omit the transaction target")
        value = int(str(tx.get("valueWei")))
        if phase == "OPEN" and tx.get("id") == "L01":
            if value <= 0:
                raise FounderPhaseError("L01 must fund the SeedEscrow with positive value")
        elif value != 0:
            raise FounderPhaseError("only L01 may carry native value")

    if phase == "DEPLOYMENT":
        if any(tx.get("signerRole") != "deployer" for tx in transactions):
            raise FounderPhaseError("all deployment transactions require the deployer")
    elif phase == "OPEN":
        expected_roles = ["founder", "opener"][len(completed) :]
        if [tx.get("signerRole") for tx in transactions] != expected_roles:
            raise FounderPhaseError("OPEN signer order must follow the unexecuted suffix")
    elif phase == "TRANCHE":
        expected_role = "relayer" if plan.get("executionMode") == "EXPIRE_COMMITMENT" else "keeper"
        if any(tx.get("signerRole") != expected_role for tx in transactions):
            raise FounderPhaseError("both tranche transactions require the keeper")
    elif phase in {"COMMIT", "SEED"}:
        if any(tx.get("signerRole") != "relayer" for tx in transactions):
            raise FounderPhaseError("permissionless phase must bind each exact relayer")


def _canonical_row_specs(plan: Mapping[str, Any]) -> Tuple[Tuple[int, str], ...]:
    phase = plan.get("phase")
    if phase == "DEPLOYMENT":
        return tuple((index, action) for index, action in enumerate(DEPLOYMENT_ACTIONS, 1))
    if phase == "OPEN":
        return ((25, "lifecycle:fund"), (26, "lifecycle:open"))
    if phase == "COMMIT":
        return (
            (27, "lifecycle:checkpointV2Start"),
            (28, "lifecycle:checkpointV2End"),
            (29, "lifecycle:commit"),
        )
    if phase == "TRANCHE":
        index = int(str(plan.get("phaseInstance")).rsplit("_", 1)[-1]) - 1
        return (
            (30 + 2 * index, "lifecycle:commitTranche:{}".format(index)),
            (31 + 2 * index, "lifecycle:executeTranche:{}".format(index)),
        )
    if phase == "SEED":
        return ((50, "lifecycle:seedAndLockAndFinalize"),)
    raise FounderPhaseError("unsupported phase")


def validate_transactions_against_canonical_plan(
    plan: Mapping[str, Any],
    canonical_transactions: Sequence[Mapping[str, Any]],
    runtime_receipt: Mapping[str, Any],
) -> None:
    """Bind budget rows, fresh runtime rows, receipts and the authored suffix.

    Gas evidence remains authoritative for the fixed action/target/calldata
    skeleton and budget only.  Fresh runtime evidence is authoritative for
    nonces, completed receipts and high-entropy calldata.
    """

    if len(canonical_transactions) != 50 or [
        row.get("sequence") for row in canonical_transactions
    ] != list(range(1, 51)):
        raise FounderPhaseError("evidence-bound gas plan is not the exact 50-row plan")
    by_sequence = {int(row["sequence"]): row for row in canonical_transactions}
    transactions = plan.get("transactions")
    if not isinstance(transactions, list):
        raise FounderPhaseError("phase transactions are missing")
    runtime_transactions = runtime_receipt.get("transactions")
    runtime_completed = runtime_receipt.get("completedPrefix")
    if not isinstance(runtime_transactions, list) or not isinstance(runtime_completed, list):
        raise FounderPhaseError("phase runtime transaction inventory is missing")
    if plan.get("completedPrefix") != plan_completed_projection(runtime_completed):
        raise FounderPhaseError("phase completedPrefix differs from canonical chain receipts")
    runtime_suffix = runtime_transactions[len(runtime_completed) :]
    if len(runtime_suffix) != len(transactions):
        raise FounderPhaseError("phase transaction count differs from runtime suffix")
    for sequence_number, (authored, runtime) in enumerate(zip(transactions, runtime_suffix), 1):
        tx = _mapping(authored, "phase transaction")
        runtime_tx = _mapping(runtime, "runtime transaction")
        expected_projection = {
            "id": runtime_tx.get("id"),
            "sequence": sequence_number,
            "chainId": 4663,
            "signerRole": runtime_tx.get("signerRole"),
            "signer": runtime_tx.get("signer"),
            "nonce": runtime_tx.get("nonce"),
            "to": runtime_tx.get("to"),
            "valueWei": runtime_tx.get("valueWei"),
            "data": runtime_tx.get("data"),
            "calldataSha256": runtime_tx.get("calldataSha256"),
            "evidenceSha256": [item.get("sha256") for item in plan.get("evidence", [])],
        }
        if dict(tx) != expected_projection:
            raise FounderPhaseError("authored transaction differs from fresh runtime evidence")

    if plan.get("executionMode") == "EXPIRE_COMMITMENT":
        return

    specs = _canonical_row_specs(plan)
    if len(specs) != len(runtime_transactions):
        raise FounderPhaseError("runtime transaction count differs from canonical phase plan")
    for runtime, (sequence, action) in zip(runtime_transactions, specs):
        tx = _mapping(runtime, "runtime transaction")
        row = _mapping(by_sequence.get(sequence), "canonical transaction {}".format(sequence))
        expected_phase = "DEPLOYMENT" if sequence <= 24 else "LIFECYCLE"
        if row.get("phase") != expected_phase or row.get("action") != action:
            raise FounderPhaseError("canonical transaction action/order mismatch")
        raw_data = row.get("calldata")
        mode = row.get("calldataMode")
        if str(row.get("valueWei")) != str(tx.get("valueWei")):
            raise FounderPhaseError("runtime value differs from budget plan: {}".format(action))
        if mode == "EXACT":
            if (
                raw_data != tx.get("data")
                or row.get("calldataSha256") != tx.get("calldataSha256")
                or calldata_sha256(raw_data) != row.get("calldataSha256")
            ):
                raise FounderPhaseError("runtime calldata differs from fixed gas plan: {}".format(action))
        elif mode not in {
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
        }:
            raise FounderPhaseError("canonical gas row has an unknown calldata mode")
        if sequence == 1:
            if (
                tx.get("to") is not None
                or row.get("contractCreation") is not True
                or str(row.get("to")).lower() != "0x" + "0" * 40
            ):
                raise FounderPhaseError("canonical D01 creation target mismatch")
        elif not _same_address(row.get("to"), tx.get("to")):
            raise FounderPhaseError("runtime target differs from canonical gas plan: {}".format(action))


def _safe_bound_json(
    repo_root: Path, binding_value: Any, label: str
) -> Tuple[Path, Mapping[str, Any]]:
    binding = _mapping(binding_value, "{} binding".format(label))
    if set(binding) != {"file", "sha256"}:
        raise FounderPhaseError("{} binding fields are not exact".format(label))
    root = repo_root.resolve()
    candidate = root / str(binding.get("file"))
    if candidate.is_symlink() or not candidate.is_file():
        raise FounderPhaseError("{} is missing or symlinked".format(label))
    path = candidate.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise FounderPhaseError("{} path escapes the repository".format(label)) from exc
    if _file_sha256(path, label) != binding.get("sha256"):
        raise FounderPhaseError("{} hash mismatch".format(label))
    return path, _mapping(load_json(path, label), label)


def _bound_gas_transactions(
    predeploy_receipt: Mapping[str, Any],
    *,
    repo_root: Path,
    deployment_intent_sha256: str,
) -> Sequence[Mapping[str, Any]]:
    bindings = _mapping(predeploy_receipt.get("bindings"), "predeploy bindings")
    _, gas = _safe_bound_json(
        repo_root, bindings.get("founderGasEvidence"), "Founder gas evidence"
    )
    transactions = gas.get("transactions")
    if (
        gas.get("evidenceType") != "metf.phase0.configured-operational-gas-evidence"
        or gas.get("schemaVersion") != 1
        or gas.get("status") != "PASS"
        or gas.get("chainId") != 4663
        or gas.get("lifecycleChainId") != 4663
        or gas.get("deploymentReceiptSha256") != deployment_intent_sha256
        or gas.get("deploymentTransactionCount") != 24
        or gas.get("lifecycleTransactionCount") != 26
        or gas.get("transactionCount") != 50
        or not isinstance(transactions, list)
    ):
        raise FounderPhaseError("Founder gas evidence is not the exact bound 24+26 plan")
    return tuple(_mapping(row, "Founder gas transaction") for row in transactions)


def _runtime_contracts(deployment_receipt: Mapping[str, Any]) -> Mapping[str, str]:
    contracts = _mapping(deployment_receipt.get("contracts"), "deployment contracts")
    resolved: Dict[str, str] = {}
    for name in ("genesisEscrow", "liquiditySeedEscrow", "zapRouter"):
        binding = _mapping(contracts.get(name), "deployment contract {}".format(name))
        address = binding.get("address")
        if not isinstance(address, str):
            raise FounderPhaseError("deployment contract address is missing: {}".format(name))
        resolved[name] = address
    return resolved


def validate_phase_clock(
    plan: Mapping[str, Any], *, now: int, evidence_window: Tuple[int, int]
) -> None:
    not_before = _utc(plan.get("notBefore"), "plan.notBefore")
    expires_at = _utc(plan.get("expiresAt"), "plan.expiresAt")
    authorization = _mapping(plan.get("authorization"), "authorization")
    signed_at = _utc(authorization.get("signedAt"), "authorization.signedAt")
    observed_at, evidence_expiry = evidence_window
    if evidence_expiry != observed_at + MAX_PHASE_LIFETIME_SECONDS:
        raise FounderPhaseError("phase evidence is not an exact one-hour window")
    if not observed_at <= signed_at <= now:
        raise FounderPhaseError("phase authorization is outside the fresh evidence window")
    if not observed_at <= not_before <= expires_at <= evidence_expiry:
        raise FounderPhaseError("phase plan is outside its evidence window")
    if expires_at - not_before > MAX_PHASE_LIFETIME_SECONDS:
        raise FounderPhaseError("phase plan lifetime exceeds one hour")
    if now < not_before or now > expires_at:
        raise FounderPhaseError("phase plan is not currently executable")


def _resolve_evidence(
    plan: Mapping[str, Any], *, evidence_root: Path
) -> Tuple[Dict[str, Tuple[Path, Mapping[str, Any]]], Tuple[int, int]]:
    if evidence_root.is_symlink() or not evidence_root.is_dir():
        raise FounderPhaseError("phase evidence root is missing or symlinked")
    root = evidence_root.resolve()
    expected = EXPECTED_EVIDENCE.get(str(plan.get("phase")))
    evidence = plan.get("evidence")
    if not isinstance(evidence, list) or tuple(item.get("kind") for item in evidence) != expected:
        raise FounderPhaseError("phase evidence order is not exact")
    resolved: Dict[str, Tuple[Path, Mapping[str, Any]]] = {}
    window: Optional[Tuple[int, int]] = None
    for item in evidence:
        binding = _mapping(item, "phase evidence")
        relative = Path(str(binding.get("file")))
        candidate = root / relative
        if candidate.is_symlink() or not candidate.is_file():
            raise FounderPhaseError("phase evidence is missing or symlinked: {}".format(relative))
        path = candidate.resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise FounderPhaseError("phase evidence path escapes the repository") from exc
        if _file_sha256(path, "phase evidence") != binding.get("sha256"):
            raise FounderPhaseError("phase evidence hash mismatch: {}".format(relative))
        observed = _utc(binding.get("observedAt"), "evidence.observedAt")
        expires = _utc(binding.get("expiresAt"), "evidence.expiresAt")
        if window is None:
            window = (observed, expires)
        elif window != (observed, expires):
            raise FounderPhaseError("phase evidence windows differ")
        value = load_json(path, "phase evidence")
        resolved[str(binding.get("kind"))] = (path, _mapping(value, "phase evidence"))
    if window is None:
        raise FounderPhaseError("phase evidence window is missing")
    return resolved, window


def _validate_predeploy_evidence(
    evidence: Mapping[str, Tuple[Path, Mapping[str, Any]]],
    *,
    repo_root: Path,
    now: int,
    deployment_receipt_sha256: str,
    roles: Mapping[str, Any],
    source_commit: str,
) -> Tuple[Tuple[int, int], Sequence[Mapping[str, Any]]]:
    request = evidence["predeployReserveRequest"][1]
    receipt = evidence["predeployReserve"][1]
    try:
        validate_json_schema(request, PREDEPLOY_REQUEST_SCHEMA)
        validate_json_schema(receipt, PREDEPLOY_RECEIPT_SCHEMA)
        from validate_predeploy_capacity import (
            PredeployValidationError,
            _reserve_formula,
            validate_predeploy_envelope,
            validate_receipt_freshness,
        )
        from scanner.metf.capacity import CapacityValidationError, build_predeploy_operational_reserve

        validate_predeploy_envelope(request)
        validate_receipt_freshness(receipt, now=now)
        _reserve_formula(receipt)
        rebuilt = build_predeploy_operational_reserve(request, repo_root=repo_root.resolve())
    except (JsonSchemaError, ImportError, OSError, PredeployValidationError, CapacityValidationError, ValueError) as exc:
        raise FounderPhaseError("predeploy reserve evidence is invalid: {}".format(exc)) from exc
    if rebuilt != receipt:
        raise FounderPhaseError("predeploy reserve receipt does not match its authenticated rebuild")
    identity = _mapping(request.get("deploymentPlanIdentity"), "predeploy deployment identity")
    if identity.get("gitCommit") != source_commit:
        raise FounderPhaseError("predeploy reserve does not bind source commit A")
    if not _same_address(identity.get("deploymentSigner"), roles.get("deployer")):
        raise FounderPhaseError("predeploy reserve does not bind the deployer")
    predeploy_roles = _mapping(identity.get("roles"), "predeploy roles")
    for role in ("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder"):
        if not _same_address(predeploy_roles.get(role), roles.get(role)):
            raise FounderPhaseError("predeploy reserve role mismatch: {}".format(role))
    references = _mapping(request.get("references"), "predeploy references")
    deployment_binding = _mapping(references.get("deploymentPlan"), "predeploy deployment plan")
    if deployment_binding.get("sha256") != deployment_receipt_sha256:
        raise FounderPhaseError("predeploy reserve does not bind the deployment receipt")
    snapshot = _mapping(receipt.get("snapshot"), "predeploy snapshot")
    window = (int(snapshot.get("timestamp")), int(str(receipt.get("expiresAt"))))
    transactions = _bound_gas_transactions(
        receipt,
        repo_root=repo_root,
        deployment_intent_sha256=deployment_receipt_sha256,
    )
    return window, transactions


def _validate_postdeploy_evidence(
    evidence: Mapping[str, Tuple[Path, Mapping[str, Any]]],
    *,
    repo_root: Path,
    deployment_intent_sha256: str,
    deployment_receipt_sha256: str,
    deployment_receipt: Mapping[str, Any],
    roles: Mapping[str, Any],
    source_commit: str,
) -> Tuple[Tuple[int, int], Sequence[Mapping[str, Any]]]:
    admission_path, admission = evidence["admissionReceipt"]
    _, capacity = evidence["capacityReceipt"]
    try:
        _validate_deployment_receipt(deployment_receipt, require_dry_run=False)
        _bind_roles_to_deployment(roles, deployment_receipt)
        _validate_admission_receipt(admission, receipt_path=admission_path, repo_root=repo_root)
        _validate_capacity_receipt(capacity, repo_root=repo_root)
    except FounderInputError as exc:
        raise FounderPhaseError(str(exc)) from exc
    admission_sha = _file_sha256(admission_path, "admission receipt")
    bindings = _mapping(capacity.get("bindings"), "capacity bindings")
    if _mapping(bindings.get("admissionReceipt"), "capacity admission binding").get(
        "sha256"
    ) != admission_sha:
        raise FounderPhaseError("capacity receipt does not bind the supplied admission receipt")
    if _mapping(bindings.get("deploymentReceipt"), "capacity deployment binding").get(
        "sha256"
    ) != deployment_receipt_sha256:
        raise FounderPhaseError("capacity receipt does not bind the deployment receipt")
    if admission.get("gitCommit") != source_commit:
        raise FounderPhaseError("admission receipt does not bind source commit A")
    if (
        deployment_receipt.get("gitCommit") != source_commit
        or _mapping(deployment_receipt.get("sourceManifest"), "deployment source").get(
            "gitCommit"
        )
        != source_commit
    ):
        raise FounderPhaseError("live deployment receipt does not bind source commit A")

    snapshot = _mapping(capacity.get("snapshot"), "capacity snapshot")
    receipt_data = _mapping(capacity.get("receiptData"), "capacity receiptData")
    observed = int(snapshot.get("timestamp"))
    expires = int(str(receipt_data.get("expiresAt")))
    if (
        expires != observed + MAX_PHASE_LIFETIME_SECONDS
        or admission.get("snapshotBlock") != snapshot.get("blockNumber")
        or admission.get("snapshotBlockHash") != snapshot.get("blockHash")
        or admission.get("snapshotTimestamp") != observed
    ):
        raise FounderPhaseError("admission/capacity snapshot identity differs")

    payers = _mapping(
        _mapping(capacity.get("gasEvidence"), "capacity gas evidence").get("payers"),
        "capacity gas payers",
    )
    for payer_name, role in {
        "deploymentSigner": "deployer",
        "founder": "founder",
        "opener": "opener",
        "keeper": "keeper",
    }.items():
        payer = _mapping(payers.get(payer_name), "capacity payer {}".format(payer_name))
        if not _same_address(payer.get("address"), roles.get(role)):
            raise FounderPhaseError("capacity payer does not bind role {}".format(role))
    _, predeploy_receipt = _safe_bound_json(
        repo_root,
        bindings.get("predeployOperationalReserve"),
        "capacity predeploy reserve",
    )
    transactions = _bound_gas_transactions(
        predeploy_receipt,
        repo_root=repo_root,
        deployment_intent_sha256=deployment_intent_sha256,
    )
    return (observed, expires), transactions


def validate_founder_phase_plan(
    plan: Mapping[str, Any],
    *,
    founder_input_path: Path,
    deployment_intent_receipt_path: Path,
    deployment_receipt_path: Path,
    release_manifest_path: Path,
    schema_path: Path = DEFAULT_SCHEMA,
    repo_root: Path = ROOT,
    evidence_root: Optional[Path] = None,
    now: Optional[int] = None,
    test_tag_trust_fixture: Optional[Mapping[str, Any]] = None,
    test_rpc_call: Optional[Any] = None,
    test_verify_capacity_signature: bool = True,
) -> None:
    try:
        validate_json_schema(plan, schema_path)
        _reject_sentinels(plan, "phasePlan")
    except (JsonSchemaError, FounderInputError) as exc:
        raise FounderPhaseError(str(exc)) from exc
    current = int(time.time()) if now is None else int(now)
    root = repo_root.resolve()
    if root == ROOT.resolve() and (
        test_rpc_call is not None or test_verify_capacity_signature is not True
    ):
        raise FounderPhaseError("test runtime verification overrides are forbidden in production")
    founder_input = _mapping(load_json(founder_input_path, "Founder input"), "Founder input")
    deployment_intent_receipt = _mapping(
        load_json(deployment_intent_receipt_path, "deployment intent receipt"),
        "deployment intent receipt",
    )
    deployment_receipt = _mapping(
        load_json(deployment_receipt_path, "deployment receipt"), "deployment receipt"
    )
    if plan.get("founderInputSha256") != _file_sha256(founder_input_path, "Founder input"):
        raise FounderPhaseError("phase plan Founder input hash mismatch")
    deployment_intent_sha = _file_sha256(
        deployment_intent_receipt_path, "deployment intent receipt"
    )
    if plan.get("deploymentIntentReceiptSha256") != deployment_intent_sha:
        raise FounderPhaseError("phase plan deployment intent receipt hash mismatch")
    deployment_sha = _file_sha256(deployment_receipt_path, "deployment receipt")
    if plan.get("deploymentReceiptSha256") != deployment_sha:
        raise FounderPhaseError("phase plan deployment receipt hash mismatch")
    if plan.get("phase") == "DEPLOYMENT":
        if deployment_sha != deployment_intent_sha or deployment_receipt != deployment_intent_receipt:
            raise FounderPhaseError("DEPLOYMENT must use the exact durable deployment intent receipt")
    elif deployment_sha == deployment_intent_sha:
        raise FounderPhaseError("post-D24 phase requires a distinct live deployment receipt")
    try:
        validate_founder_input(
            founder_input,
            deployment_receipt_path=deployment_intent_receipt_path,
            release_manifest_path=release_manifest_path,
            repo_root=root,
            test_tag_trust_fixture=test_tag_trust_fixture,
            now=current,
        )
    except FounderInputError as exc:
        raise FounderPhaseError("durable Founder acceptance: {}".format(exc)) from exc

    roles = _mapping(founder_input.get("roles"), "Founder roles")
    evidence, declared_window = _resolve_evidence(
        plan,
        evidence_root=root if evidence_root is None else evidence_root,
    )
    source_commit = str(_mapping(founder_input.get("release"), "Founder release").get("sourceCommit"))
    if plan.get("phase") == "DEPLOYMENT":
        semantic_window, canonical_transactions = _validate_predeploy_evidence(
            evidence,
            repo_root=root,
            now=current,
            deployment_receipt_sha256=deployment_intent_sha,
            roles=roles,
            source_commit=source_commit,
        )
    else:
        semantic_window, canonical_transactions = _validate_postdeploy_evidence(
            evidence,
            repo_root=root,
            deployment_intent_sha256=deployment_intent_sha,
            deployment_receipt_sha256=deployment_sha,
            deployment_receipt=deployment_receipt,
            roles=roles,
            source_commit=source_commit,
        )
    if semantic_window != declared_window:
        raise FounderPhaseError("phase evidence metadata does not match receipt semantics")
    runtime = evidence["phaseRuntime"][1]
    snapshot_receipt = (
        evidence["predeployReserve"][1]
        if plan.get("phase") == "DEPLOYMENT"
        else evidence["capacityReceipt"][1]
    )
    snapshot = _mapping(snapshot_receipt.get("snapshot"), "phase snapshot")
    runtime_snapshot = _mapping(runtime.get("snapshot"), "phase runtime snapshot")
    if runtime_snapshot != {
        "blockNumber": int(snapshot.get("blockNumber")),
        "blockHash": snapshot.get("blockHash"),
        "timestamp": int(snapshot.get("timestamp")),
    }:
        raise FounderPhaseError("phase runtime snapshot differs from authenticated evidence")
    active_deployment = (
        deployment_intent_receipt if plan.get("phase") == "DEPLOYMENT" else deployment_receipt
    )
    active_deployment_sha = (
        deployment_intent_sha if plan.get("phase") == "DEPLOYMENT" else deployment_sha
    )
    bound_evidence_hashes = [item.get("sha256") for item in plan.get("evidence", [])[:2]]
    capacity_receipt = (
        {} if plan.get("phase") == "DEPLOYMENT" else evidence["capacityReceipt"][1]
    )
    try:
        validate_phase_runtime_receipt(
            runtime,
            phase=str(plan.get("phase")),
            phase_instance=str(plan.get("phaseInstance")),
            deployment_receipt_sha256=active_deployment_sha,
            bound_evidence_sha256=bound_evidence_hashes,
            contracts=_runtime_contracts(active_deployment),
            capacity_receipt=capacity_receipt,
            capacity_signer=str(roles.get("capacitySigner")),
            rpc_call=test_rpc_call,
            verify_signature=test_verify_capacity_signature,
        )
    except PhaseRuntimeError as exc:
        raise FounderPhaseError("phase runtime evidence: {}".format(exc)) from exc
    validate_phase_clock(plan, now=current, evidence_window=semantic_window)
    validate_phase_transaction_contract(plan, roles)
    validate_transactions_against_canonical_plan(plan, canonical_transactions, runtime)

    expected_plan_digest = phase_plan_digest(plan)
    if plan.get("planDigest") != expected_plan_digest:
        raise FounderPhaseError("phase plan digest mismatch")
    authorization = _mapping(plan.get("authorization"), "authorization")
    if not _same_address(authorization.get("signer"), roles.get("founder")):
        raise FounderPhaseError("phase authorization signer is not the Founder")
    expected_authorization_digest = phase_authorization_digest(plan)
    if authorization.get("digest") != expected_authorization_digest:
        raise FounderPhaseError("phase authorization digest mismatch")
    try:
        verify_eip191_signature(
            address=roles.get("founder"),
            digest=expected_authorization_digest,
            signature=authorization.get("signature"),
            label="Founder phase authorization",
        )
    except FounderInputError as exc:
        raise FounderPhaseError(str(exc)) from exc


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--founder-input", type=Path, required=True)
    parser.add_argument("--deployment-intent-receipt", type=Path, required=True)
    parser.add_argument("--deployment-receipt", type=Path, required=True)
    parser.add_argument("--release-manifest", type=Path, required=True)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument(
        "--evidence-root",
        type=Path,
        required=True,
        help="external content-addressed phase evidence package; keeps Source B/C checkout clean",
    )
    args = parser.parse_args(argv)
    try:
        plan = _mapping(load_json(args.plan, "Founder phase plan"), "Founder phase plan")
        validate_founder_phase_plan(
            plan,
            founder_input_path=args.founder_input,
            deployment_intent_receipt_path=args.deployment_intent_receipt,
            deployment_receipt_path=args.deployment_receipt,
            release_manifest_path=args.release_manifest,
            schema_path=args.schema,
            repo_root=args.repo_root,
            evidence_root=args.evidence_root,
        )
    except (FounderPhaseError, FounderInputError, JsonSchemaError, OSError, ValueError) as exc:
        print("Founder phase validation failed: {}".format(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "PASS",
                "phase": plan["phase"],
                "phaseInstance": plan["phaseInstance"],
                "planDigest": plan["planDigest"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
