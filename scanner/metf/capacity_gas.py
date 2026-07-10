"""Collect real Task-13 operational-gas evidence without broadcasting.

The collector runs Task 10's exact 24-transaction deployment plan on a local
Robinhood-mainnet Anvil fork, continues through the 24/26 role-bound launch
transactions on that same state, and archives every estimate/send/receipt JSON
RPC exchange byte-for-byte.  It then captures current public Robinhood Orbit
gas pricing and NodeInterface poster components for the exact calldata plan.

No private key or production-valid capacity signature is accepted.  The
lifecycle runs on a separately attested shadow graph with an Anvil-owned
capacity signer.  Target and shadow are compiled from the same Source A and
compared after masking only compiler-declared immutable references.  Shadow
signatures are provably invalid for the production deployment graph.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .capacity import (
    LIFECYCLE_REHEARSAL_CHAIN_ID,
    NODE_INTERFACE,
    PREDEPLOY_TOOLCHAIN,
    ZERO_ADDRESS,
    CapacityPolicy,
    CapacityValidationError,
    _address,
    _capacity_authorization_from_calldata,
    _decimalize_ints,
    _deployment_plan_identity,
    _expected_lifecycle_actions,
    _hash,
    _hex_bytes,
    _integer,
    _lifecycle_selector,
    _mapping,
    _node_interface_l1_calldata,
    _rpc_tx_object,
    _safe_artifact,
    _selector,
    _strict_json,
    _source_replay_identity,
    _uint_string,
    capacity_receipt_digest,
    validate_founder_gas_evidence,
)
from .rpc import keccak256


COLLECTION_REQUEST_TYPE = "metf.phase0.operational-gas-collection-request"
REHEARSAL_ARCHIVE_TYPE = "metf.phase0.stateful-operational-gas-rehearsal-rpc"
ORBIT_ARCHIVE_TYPE = "metf.phase0.orbit-operational-gas-pricing-rpc"
GAS_EVIDENCE_TYPE = "metf.phase0.configured-operational-gas-evidence"
ROBINHOOD_MAINNET_RPC = "https://rpc.mainnet.chain.robinhood.com"

BASE_REFERENCE_KEYS = {
    "capacityPolicy",
    "deploymentPlan",
    "shadowDeploymentPlan",
    "deploymentBuildInfo",
    "deploymentBytecodeManifest",
}
PAYER_ROLES = ("deploymentSigner", "operational", "founder", "opener", "keeper")
ORBIT_NONCE_ROLES = ("deploymentSigner", "founder", "opener", "keeper")
SIGNATURE_RE = re.compile(r"^0x[0-9a-f]{130}$")


class GasCollectionError(CapacityValidationError):
    pass


class _SetupRecorder:
    """Archive every state-changing rehearsal RPC outside the priced plan."""

    def __init__(self, rpc: Any) -> None:
        self.rpc = rpc
        if len(rpc.setup_records) != 2:
            raise GasCollectionError("Task10 setup RPC hand-off must contain exactly two records")
        self._completed = [0] * len(rpc.setup_records)

    def record(self, method: str, params: List[Any], planned_completed: int) -> Any:
        result = self.rpc.record_setup(method, params)
        self._completed.append(planned_completed)
        return result

    def export(self) -> List[Dict[str, Any]]:
        if len(self._completed) != len(self.rpc.setup_records):
            raise GasCollectionError("setup RPC marker count mismatch")
        return [
            {**dict(record), "plannedTransactionsCompleted": completed}
            for record, completed in zip(self.rpc.setup_records, self._completed)
        ]


def _task10_module(repo_root: Path) -> Tuple[Any, Any]:
    script_dir = repo_root / "contracts" / "script"
    inserted = False
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
        inserted = True
    try:
        from anvil_deployment_rehearsal import (  # type: ignore
            JsonRpcClient,
            LocalAnvilDeployment,
        )

        return JsonRpcClient, LocalAnvilDeployment
    except ImportError as exc:
        raise GasCollectionError("Task10 local-Anvil rehearsal interface is unavailable") from exc
    finally:
        if inserted:
            sys.path.remove(str(script_dir))


def _canonical_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(dict(value), sort_keys=True, separators=(",", ":")) + "\n").encode()


def _stage_json(
    staging_path: Path,
    final_path: Path,
    value: Mapping[str, Any],
    repo_root: Path,
) -> Dict[str, str]:
    root = repo_root.resolve()
    target = final_path.resolve()
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise GasCollectionError("collector output must stay inside repo_root") from exc
    if ".." in relative.parts or target.is_symlink() or staging_path.is_symlink():
        raise GasCollectionError("collector output path is unsafe")
    raw = _canonical_bytes(value)
    staging_path.parent.mkdir(parents=True, exist_ok=True)
    staging_path.write_bytes(raw)
    return {"file": relative.as_posix(), "sha256": hashlib.sha256(raw).hexdigest()}


def _word(value: int) -> bytes:
    if value < 0 or value >= 1 << 256:
        raise GasCollectionError("ABI uint256 is out of range")
    return value.to_bytes(32, "big")


def _address_word(value: str) -> bytes:
    return bytes(12) + bytes.fromhex(_address(value, "ABI address")[2:])


def _capacity_call(action: str, data: Mapping[str, Any], signature: str) -> bytes:
    if action not in {"lifecycle:open", "lifecycle:commit"}:
        raise GasCollectionError("capacity call action is invalid")
    if not isinstance(signature, str) or SIGNATURE_RE.fullmatch(signature) is None:
        raise GasCollectionError("capacity authorization signature must be canonical 65-byte hex")
    capacity_receipt_digest(data)
    fields = b"".join(
        (
            _word(_uint_string(data.get("chainId"), "authorization chainId", 1)),
            _address_word(str(data.get("genesis"))),
            bytes.fromhex(_hash(data.get("routesHash"), "authorization routesHash")[2:]),
            bytes.fromhex(_hash(data.get("seedConfigHash"), "authorization seedConfigHash")[2:]),
            _word(_uint_string(data.get("snapshotBlock"), "authorization snapshotBlock", 1)),
            _word(_uint_string(data.get("snapshotTimestamp"), "authorization snapshotTimestamp", 1)),
            _word(_uint_string(data.get("cap"), "authorization cap", 1)),
            _word(_uint_string(data.get("founderNotional"), "authorization founderNotional", 1)),
            _word(_uint_string(data.get("expiresAt"), "authorization expiresAt", 1)),
            _word(_uint_string(data.get("nonce"), "authorization nonce")),
            _word(11 * 32),
            _word(65),
        )
    )
    raw_signature = bytes.fromhex(signature[2:])
    return _lifecycle_selector(action) + fields + raw_signature + bytes(31)


def _pricing_capacity_call(action: str) -> bytes:
    receipt_bytes = hashlib.shake_256((action + ":receipt-pricing").encode()).digest(10 * 32)
    signature = hashlib.shake_256((action + ":signature-pricing").encode()).digest(65)
    return (
        _lifecycle_selector(action)
        + receipt_bytes
        + _word(11 * 32)
        + _word(65)
        + signature
        + bytes(31)
    )


def _typed_data_for_rpc(data: Mapping[str, Any]) -> Dict[str, Any]:
    fields = [
        {"name": "chainId", "type": "uint256"},
        {"name": "genesis", "type": "address"},
        {"name": "routesHash", "type": "bytes32"},
        {"name": "seedConfigHash", "type": "bytes32"},
        {"name": "snapshotBlock", "type": "uint256"},
        {"name": "snapshotTimestamp", "type": "uint256"},
        {"name": "cap", "type": "uint256"},
        {"name": "founderNotional", "type": "uint256"},
        {"name": "expiresAt", "type": "uint256"},
        {"name": "nonce", "type": "uint256"},
    ]
    return {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            "CapacityReceiptData": fields,
        },
        "primaryType": "CapacityReceiptData",
        "domain": {
            "name": "mETF Capacity Receipt",
            "version": "1",
            "chainId": data["chainId"],
            "verifyingContract": data["genesis"],
        },
        "message": dict(data),
    }


def _rpc_quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]*)", value) is None:
        raise GasCollectionError("{} is not a canonical RPC quantity".format(label))
    return int(value, 16)


def _eth_call_uint(rpc: Any, target: str, signature: str, args: bytes = b"") -> int:
    result = rpc.call(
        "eth_call",
        [{"to": _address(target, "eth_call target"), "data": "0x" + (_selector(signature) + args).hex()}, "latest"],
    )
    raw = _hex_bytes(result, "eth_call uint result")
    if len(raw) != 32:
        raise GasCollectionError("eth_call uint result must be one ABI word")
    return int.from_bytes(raw, "big")


def _latest_block(rpc: Any) -> Dict[str, Any]:
    block = rpc.call("eth_getBlockByNumber", ["latest", False])
    if not isinstance(block, dict):
        raise GasCollectionError("latest block response is missing")
    return block


def _wait_for_receipt(rpc: Any, tx_hash: str, *, record: bool) -> Mapping[str, Any]:
    for _ in range(600):
        value = rpc.call("eth_getTransactionReceipt", [tx_hash])
        if isinstance(value, dict):
            result = rpc.record("eth_getTransactionReceipt", [tx_hash]) if record else value
            if not isinstance(result, dict):
                raise GasCollectionError("mined receipt disappeared")
            return result
        time.sleep(0.02)
    raise GasCollectionError("transaction was not mined")


def _send_setup(
    rpc: Any,
    setup: _SetupRecorder,
    transaction: Mapping[str, Any],
    planned_completed: int,
) -> Mapping[str, Any]:
    tx_hash = setup.record(
        "eth_sendTransaction", [dict(transaction)], planned_completed
    )
    if not isinstance(tx_hash, str):
        raise GasCollectionError("setup transaction returned no hash")
    for _ in range(600):
        value = rpc.call("eth_getTransactionReceipt", [tx_hash])
        if isinstance(value, dict):
            receipt = setup.record(
                "eth_getTransactionReceipt", [tx_hash], planned_completed
            )
            break
        time.sleep(0.02)
    else:
        raise GasCollectionError("setup transaction was not mined")
    if not isinstance(receipt, dict) or receipt.get("status") != "0x1":
        raise GasCollectionError("setup transaction reverted")
    return receipt


def _send_recorded(rpc: Any, transaction: Mapping[str, Any]) -> Dict[str, Any]:
    start = len(rpc.records)
    estimate = rpc.record("eth_estimateGas", [dict(transaction)])
    estimate_units = _rpc_quantity(estimate, "eth_estimateGas")
    send_transaction = {**dict(transaction), "gas": hex(estimate_units * 2)}
    tx_hash = rpc.record("eth_sendTransaction", [send_transaction])
    if not isinstance(tx_hash, str):
        raise GasCollectionError("recorded transaction returned no hash")
    receipt = _wait_for_receipt(rpc, tx_hash, record=True)
    if receipt.get("status") != "0x1" or receipt.get("transactionHash") != tx_hash:
        trace = rpc.call("debug_traceTransaction", [tx_hash, {"tracer": "callTracer"}])
        raise GasCollectionError(
            "recorded transaction reverted or mismatched: receipt={} trace={}".format(
                json.dumps(receipt, sort_keys=True, separators=(",", ":")),
                json.dumps(trace, sort_keys=True, separators=(",", ":"))[-4_000:],
            )
        )
    records = rpc.records[start : start + 3]
    if len(records) != 3:
        raise GasCollectionError("recorded transaction did not produce three RPC records")
    return {
        "estimate": estimate_units,
        "txHash": _hash(tx_hash, "transaction hash"),
        "receipt": receipt,
        "estimateEvidenceSha256": records[0]["responseSha256"],
        "receiptEvidenceSha256": records[2]["responseSha256"],
    }


def _impersonate_and_fund(
    setup: _SetupRecorder,
    address: str,
    planned_completed: int,
    value: int = 10**21,
) -> None:
    normalized = _address(address, "rehearsal payer")
    setup.record("anvil_impersonateAccount", [normalized], planned_completed)
    setup.record("anvil_setBalance", [normalized, hex(value)], planned_completed)


def _set_next_timestamp(
    rpc: Any, setup: _SetupRecorder, timestamp: int, planned_completed: int
) -> None:
    latest = _latest_block(rpc)
    current = _rpc_quantity(latest.get("timestamp"), "latest timestamp")
    target = _integer(timestamp, "next timestamp", current + 1)
    setup.record("evm_setNextBlockTimestamp", [target], planned_completed)
    setup.record("evm_mine", [], planned_completed)


def _mine_blocks(setup: _SetupRecorder, count: int, planned_completed: int) -> None:
    remaining = _integer(count, "mine block count", 1)
    # anvil_mine accepts a quantity and avoids hundreds of HTTP round trips.
    setup.record("anvil_mine", [hex(remaining)], planned_completed)


def _authorization_entry(
    rpc: Any,
    *,
    action: str,
    signer: str,
    genesis: str,
    routes_hash: str,
    seed_hash: str,
    cap: int,
    founder_notional: int,
    nonce: int,
) -> Tuple[Dict[str, Any], str]:
    block = _latest_block(rpc)
    timestamp = _rpc_quantity(block.get("timestamp"), "authorization timestamp")
    data = {
        "chainId": str(LIFECYCLE_REHEARSAL_CHAIN_ID),
        "genesis": genesis,
        "routesHash": routes_hash,
        "seedConfigHash": seed_hash,
        "snapshotBlock": str(_rpc_quantity(block.get("number"), "authorization block")),
        "snapshotTimestamp": str(timestamp),
        "cap": str(cap),
        "founderNotional": str(founder_notional),
        "expiresAt": str(timestamp + 3_600),
        "nonce": str(nonce),
    }
    typed = _typed_data_for_rpc(data)
    signature = rpc.call(
        "eth_signTypedData_v4",
        [signer, json.dumps(typed, separators=(",", ":"))],
    )
    if not isinstance(signature, str) or SIGNATURE_RE.fullmatch(signature) is None:
        raise GasCollectionError("capacity signature is missing or malformed")
    expected = {
        "chainId": LIFECYCLE_REHEARSAL_CHAIN_ID,
        "genesis": genesis,
        "routesHash": routes_hash,
        "seedConfigHash": seed_hash,
        "cap": cap,
        "founderNotional": founder_notional,
        "nonce": nonce,
    }
    capacity_receipt_digest(data)
    for key, value in expected.items():
        observed = data.get(key)
        if key in {"genesis", "routesHash", "seedConfigHash"}:
            if str(observed).lower() != str(value).lower():
                raise GasCollectionError("{} authorization binding mismatch".format(action))
        elif _uint_string(observed, "authorization {}".format(key)) != value:
            raise GasCollectionError("{} authorization binding mismatch".format(action))
    return data, signature


def _build_shadow_lifecycle_binding(
    target: Mapping[str, Any],
    shadow: Mapping[str, Any],
    target_sha256: str,
    shadow_sha256: str,
    transactions: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    target_attestation = _mapping(target.get("buildAttestation"), "target build attestation")
    shadow_attestation = _mapping(shadow.get("buildAttestation"), "shadow build attestation")
    target_contracts = _mapping(target_attestation.get("contracts"), "target attested contracts")
    shadow_contracts = _mapping(shadow_attestation.get("contracts"), "shadow attested contracts")
    if set(target_contracts) != set(shadow_contracts):
        raise GasCollectionError("target/shadow attested contract sets differ")
    masked = {}
    for key in sorted(target_contracts):
        target_entry = _mapping(target_contracts[key], "target attested contract")
        shadow_entry = _mapping(shadow_contracts[key], "shadow attested contract")
        target_runtime = bytearray(_hex_bytes(target_entry.get("runtimeBytecode"), "target runtime"))
        shadow_runtime = bytearray(_hex_bytes(shadow_entry.get("runtimeBytecode"), "shadow runtime"))
        if len(target_runtime) != len(shadow_runtime):
            raise GasCollectionError("target/shadow runtime lengths differ")
        for entry, runtime in ((target_entry, target_runtime), (shadow_entry, shadow_runtime)):
            references = entry.get("immutableReferences")
            if not isinstance(references, list):
                raise GasCollectionError("compiler immutable references are missing")
            for raw_reference in references:
                reference = _mapping(raw_reference, "compiler immutable reference")
                start = _integer(reference.get("start"), "immutable start")
                length = _integer(reference.get("length"), "immutable length", 1)
                if start + length > len(runtime):
                    raise GasCollectionError("compiler immutable reference exceeds runtime")
                runtime[start : start + length] = bytes(length)
        if target_runtime != shadow_runtime:
            raise GasCollectionError("shadow runtime differs outside compiler immutables")
        masked[key] = hashlib.sha256(bytes(target_runtime)).hexdigest()

    target_signer = _address(
        _mapping(target.get("roles"), "target roles").get("capacitySigner"),
        "target capacity signer",
    )
    shadow_signer = _address(
        _mapping(shadow.get("roles"), "shadow roles").get("capacitySigner"),
        "shadow capacity signer",
    )
    if target_signer == shadow_signer:
        raise GasCollectionError("shadow capacity signer must differ from target")
    result = {
        "scope": "gas-only-shadow-lifecycle-not-production-security-proof",
        "targetDeploymentReceiptSha256": target_sha256,
        "shadowDeploymentReceiptSha256": shadow_sha256,
        "targetGraphHash": _hash(target.get("graphHash"), "target graphHash"),
        "shadowGraphHash": _hash(shadow.get("graphHash"), "shadow graphHash"),
        "targetCapacitySigner": target_signer,
        "shadowCapacitySigner": shadow_signer,
        "compilerInputSha256": target_attestation.get("compilerInputSha256"),
        "compilerOutputSha256": target_attestation.get("compilerOutputSha256"),
        "bytecodeManifestSha256": target_attestation.get("bytecodeManifestSha256"),
        "maskedRuntimeSha256": masked,
    }
    for action, digest_key, recovered_key in (
        ("lifecycle:open", "openDigest", "openRecoveredSigner"),
        ("lifecycle:commit", "commitDigest", "commitRecoveredSigner"),
    ):
        matches = [row for row in transactions if row.get("action") == action]
        if len(matches) != 1:
            raise GasCollectionError("capacity authorization transaction is missing")
        digest, recovered = _capacity_authorization_from_calldata(
            _hex_bytes(matches[0].get("calldata"), "capacity calldata"), action
        )
        if recovered != shadow_signer or recovered == target_signer:
            raise GasCollectionError("shadow capacity signature is target-replayable")
        result[digest_key] = digest
        result[recovered_key] = recovered
    return result


def _expected_payers(request: Mapping[str, Any], deployment: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    raw = _mapping(request.get("expectedPayers"), "expected payers")
    if set(raw) != set(PAYER_ROLES):
        raise GasCollectionError("expected payer roles are not exact")
    intent = _mapping(deployment.get("deploymentIntent"), "deployment intent")
    roles = _mapping(deployment.get("roles"), "deployment roles")
    signer = _address(intent.get("signer"), "deployment signer")
    deployment_nonce = _integer(intent.get("nonce"), "deployment nonce")
    expected_addresses = {
        "deploymentSigner": signer,
        "operational": signer,
        "founder": _address(roles.get("founder"), "founder"),
        "opener": _address(roles.get("opener"), "opener"),
        "keeper": _address(roles.get("keeper"), "keeper"),
    }
    result: Dict[str, Dict[str, Any]] = {}
    for role in PAYER_ROLES:
        payer = _mapping(raw.get(role), "expected payer {}".format(role))
        if set(payer) != {"address", "startNonce"}:
            raise GasCollectionError("expected payer fields are not exact")
        address = _address(payer.get("address"), "expected payer address")
        nonce = _uint_string(payer.get("startNonce"), "expected payer startNonce")
        if address != expected_addresses[role]:
            raise GasCollectionError("expected payer address differs from Task10")
        result[role] = {"address": address, "startNonce": str(nonce)}
    if (
        int(result["deploymentSigner"]["startNonce"]) != deployment_nonce
        or int(result["operational"]["startNonce"]) != deployment_nonce + 24
    ):
        raise GasCollectionError("deployment payer nonces differ from Task10")
    return result


def _gas_row(
    *,
    sequence: int,
    phase: str,
    action: str,
    payer: str,
    nonce: int,
    to: str,
    creation: bool,
    value: int,
    calldata: bytes,
    pricing_calldata: bytes,
    mode: str,
    execution: Mapping[str, Any],
) -> Dict[str, Any]:
    receipt = _mapping(execution.get("receipt"), "transaction receipt")
    replay = _rpc_quantity(receipt.get("gasUsed"), "receipt gasUsed")
    estimate = _integer(execution.get("estimate"), "transaction estimate", 1)
    return {
        "sequence": sequence,
        "phase": phase,
        "action": action,
        "from": payer,
        "nonce": str(nonce),
        "to": to,
        "contractCreation": creation,
        "valueWei": str(value),
        "calldata": "0x" + calldata.hex(),
        "pricingCalldata": "0x" + pricing_calldata.hex(),
        "calldataMode": mode,
        "calldataSha256": hashlib.sha256(calldata).hexdigest(),
        "pricingCalldataSha256": hashlib.sha256(pricing_calldata).hexdigest(),
        "l2ReplayGasUnits": str(replay),
        "ethEstimateGasUnits": str(estimate),
        "budgetedL2ExecutionGasUnits": str(max(replay, estimate)),
        "posterGasUnits": "0",
        "rehearsalEvidenceSha256": execution["receiptEvidenceSha256"],
        "estimateGasEvidenceSha256": execution["estimateEvidenceSha256"],
        "posterEvidenceSha256": "0" * 64,
    }


def _deployment_rows(session: Any) -> List[Dict[str, Any]]:
    artifact = _mapping(session.artifact, "Task10 local execution artifact")
    raw_rows = artifact.get("transactions")
    if not isinstance(raw_rows, list) or len(raw_rows) != 24:
        raise GasCollectionError("Task10 local execution must contain 24 transactions")
    records = session.rpc.records
    result = []
    for index, raw in enumerate(raw_rows):
        row = _mapping(raw, "Task10 local transaction")
        calldata = _hex_bytes(row.get("data"), "Task10 transaction calldata")
        receipt = _mapping(row.get("receipt"), "Task10 transaction receipt")
        evidence = {
            "estimate": _rpc_quantity(row.get("estimatedGas"), "Task10 estimatedGas"),
            "receipt": receipt,
            "estimateEvidenceSha256": records[1 + index * 6]["responseSha256"],
            "receiptEvidenceSha256": records[3 + index * 6]["responseSha256"],
        }
        creation = row.get("contractCreation") is True
        result.append(
            _gas_row(
                sequence=index + 1,
                phase="DEPLOYMENT",
                action=str(row.get("action")),
                payer=str(row.get("from")),
                nonce=_rpc_quantity(row.get("nonce"), "Task10 tx nonce"),
                to=ZERO_ADDRESS if creation else str(row.get("to")),
                creation=creation,
                value=_rpc_quantity(row.get("value"), "Task10 tx value"),
                calldata=calldata,
                pricing_calldata=calldata,
                mode="EXACT",
                execution=evidence,
            )
        )
    return result


def _record_lifecycle(
    session: Any,
    *,
    deployment: Mapping[str, Any],
    payers: Mapping[str, Mapping[str, Any]],
    setup: _SetupRecorder,
) -> List[Dict[str, Any]]:
    rpc = session.rpc
    if (
        _rpc_quantity(rpc.call("eth_chainId", []), "lifecycle rehearsal chainId")
        != LIFECYCLE_REHEARSAL_CHAIN_ID
    ):
        raise GasCollectionError("lifecycle rehearsal must retain the Robinhood mainnet domain")
    contracts = _mapping(deployment.get("contracts"), "deployment contracts")
    genesis = _address(_mapping(contracts.get("genesisEscrow"), "GenesisEscrow").get("address"), "GenesisEscrow")
    seed = _address(
        _mapping(contracts.get("liquiditySeedEscrow"), "LiquiditySeedEscrow").get("address"),
        "LiquiditySeedEscrow",
    )
    roles = _mapping(deployment.get("roles"), "deployment roles")
    capacity_signer = _address(roles.get("capacitySigner"), "capacity signer")
    unlocked = sorted({
        _address(value, "Anvil account")
        for value in (rpc.call("eth_accounts", []) or [])
    })
    if capacity_signer not in unlocked:
        raise GasCollectionError("shadow capacity signer is not an Anvil-unlocked test account")
    prepared_payers = set()
    for role in PAYER_ROLES:
        payer_address = _address(payers[role]["address"], "rehearsal payer")
        if payer_address not in prepared_payers:
            _impersonate_and_fund(setup, payer_address, 24)
            prepared_payers.add(payer_address)
        observed = _rpc_quantity(
            rpc.call("eth_getTransactionCount", [payers[role]["address"], "latest"]),
            "local payer nonce",
        )
        expected_local_nonce = int(payers[role]["startNonce"])
        if role == "deploymentSigner":
            expected_local_nonce += 24
        if observed != expected_local_nonce:
            raise GasCollectionError("local payer nonce differs from content-addressed request")

    routes = deployment.get("routes")
    if not isinstance(routes, list) or len(routes) != 5:
        raise GasCollectionError("deployment routes are missing")
    has_v2 = any(_mapping(route, "deployment route").get("venue") == "v2" for route in routes)
    expected_actions = _expected_lifecycle_actions(has_v2)
    founder_notional = _integer(deployment.get("requiredFounderNotional"), "founder notional", 1)
    genesis_policy = _mapping(deployment.get("genesisPolicy"), "genesis policy")
    cap = _integer(genesis_policy.get("minRaise"), "minimum raise", 1)
    routes_hash = _hash(deployment.get("routeHash"), "routeHash")
    seed_hash = _hash(deployment.get("seedConfigHash"), "seedConfigHash")
    nonce_counts = {role: 0 for role in PAYER_ROLES}
    rows: List[Dict[str, Any]] = []

    def send(action: str, calldata: bytes, pricing: bytes, mode: str, target: str, value: int = 0) -> None:
        action_index = len(rows)
        expected_action, _target_role, _length, expected_mode, payer_role = expected_actions[action_index]
        if action != expected_action or mode != expected_mode:
            raise GasCollectionError("internal lifecycle action order mismatch")
        payer = str(payers[payer_role]["address"])
        nonce = int(payers[payer_role]["startNonce"]) + nonce_counts[payer_role]
        transaction = {
            "from": payer,
            "to": target,
            "data": "0x" + calldata.hex(),
            "value": hex(value),
            "nonce": hex(nonce),
        }
        try:
            execution = _send_recorded(rpc, transaction)
        except Exception as exc:
            raise GasCollectionError("{} rehearsal transaction failed: {}".format(action, exc)) from exc
        rows.append(
            _gas_row(
                sequence=25 + action_index,
                phase="LIFECYCLE",
                action=action,
                payer=payer,
                nonce=nonce,
                to=target,
                creation=False,
                value=value,
                calldata=calldata,
                pricing_calldata=pricing,
                mode=mode,
                execution=execution,
            )
        )
        nonce_counts[payer_role] += 1

    fund = _lifecycle_selector("lifecycle:fund")
    send("lifecycle:fund", fund, fund, "EXACT", seed, founder_notional)

    open_data, open_signature = _authorization_entry(
        rpc,
        action="lifecycle:open",
        signer=capacity_signer,
        genesis=genesis,
        routes_hash=routes_hash,
        seed_hash=seed_hash,
        cap=cap,
        founder_notional=founder_notional,
        nonce=1,
    )
    open_call = _capacity_call("lifecycle:open", open_data, open_signature)
    send(
        "lifecycle:open",
        open_call,
        _pricing_capacity_call("lifecycle:open"),
        "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
        genesis,
    )

    per_wallet_cap = _integer(genesis_policy.get("perWalletCap"), "per-wallet cap", 1)
    remaining = cap
    excluded = {str(payers[role]["address"]).lower() for role in PAYER_ROLES}
    excluded.add(capacity_signer)
    depositors = [account for account in sorted(unlocked) if account not in excluded]
    required_depositors = (cap + per_wallet_cap - 1) // per_wallet_cap
    if len(depositors) < required_depositors:
        raise GasCollectionError("Anvil does not expose enough non-role depositors for setup")
    for depositor in depositors[:required_depositors]:
        amount = min(remaining, per_wallet_cap)
        amount -= amount % 500
        if amount == 0:
            raise GasCollectionError("deposit setup cannot satisfy 500-wei alignment")
        transaction = {
            "from": depositor,
            "to": genesis,
            "data": "0x",
            "value": hex(amount),
            "nonce": rpc.call("eth_getTransactionCount", [depositor, "latest"]),
        }
        _send_setup(rpc, setup, transaction, 24 + len(rows))
        remaining -= amount
    if remaining != 0:
        raise GasCollectionError("deposit setup did not reach the exact minimum raise")

    window_end = _eth_call_uint(rpc, genesis, "windowEnd()")
    if has_v2:
        _set_next_timestamp(rpc, setup, window_end - 3_600, 24 + len(rows))
        checkpoint = _lifecycle_selector("lifecycle:checkpointV2Start")
        send("lifecycle:checkpointV2Start", checkpoint, checkpoint, "EXACT", genesis)
        _set_next_timestamp(rpc, setup, window_end - 300, 24 + len(rows))
        checkpoint = _lifecycle_selector("lifecycle:checkpointV2End")
        send("lifecycle:checkpointV2End", checkpoint, checkpoint, "EXACT", genesis)
    _set_next_timestamp(rpc, setup, window_end, 24 + len(rows))

    commit_data, commit_signature = _authorization_entry(
        rpc,
        action="lifecycle:commit",
        signer=capacity_signer,
        genesis=genesis,
        routes_hash=routes_hash,
        seed_hash=seed_hash,
        cap=cap,
        founder_notional=founder_notional,
        nonce=2,
    )
    commit_call = _capacity_call("lifecycle:commit", commit_data, commit_signature)
    send(
        "lifecycle:commit",
        commit_call,
        _pricing_capacity_call("lifecycle:commit"),
        "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE",
        genesis,
    )

    basket_budget = _eth_call_uint(rpc, genesis, "basketBudget()")
    rates = [
        _eth_call_uint(rpc, genesis, "referenceRateX18(uint256)", _word(index))
        for index in range(5)
    ]
    max_tranche = basket_budget // 10
    max_tranche -= max_tranche % 5
    executed = 0
    for index in range(10):
        amount = basket_budget - executed if index == 9 else max_tranche
        leg = amount // 5
        min_out = [leg * rate * 97 // 10**20 for rate in rates]
        salt = keccak256("mETF Task13 lifecycle tranche {}".format(index).encode())
        commitment = keccak256(
            b"".join(
                (
                    _word(LIFECYCLE_REHEARSAL_CHAIN_ID),
                    _address_word(genesis),
                    bytes.fromhex(routes_hash[2:]),
                    _word(index),
                    _word(executed),
                    _word(amount),
                    *( _word(value) for value in min_out ),
                    salt,
                )
            )
        )
        commit_tranche = _lifecycle_selector("lifecycle:commitTranche:{}".format(index)) + commitment
        pricing_commitment = hashlib.shake_256(
            "lifecycle:commitTranche:{}:pricing".format(index).encode()
        ).digest(32)
        pricing_commit = _lifecycle_selector("lifecycle:commitTranche:{}".format(index)) + pricing_commitment
        send(
            "lifecycle:commitTranche:{}".format(index),
            commit_tranche,
            pricing_commit,
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
            genesis,
        )
        _mine_blocks(setup, 50, 24 + len(rows))
        latest = _latest_block(rpc)
        current_timestamp = _rpc_quantity(latest.get("timestamp"), "tranche timestamp")
        last_success = _eth_call_uint(rpc, genesis, "lastSuccessfulTrancheAt()")
        first_success = _eth_call_uint(rpc, genesis, "firstSuccessfulTrancheAt()")
        earliest = max(current_timestamp + 1, last_success + 720 if last_success else current_timestamp + 1)
        if index == 9 and first_success:
            earliest = max(earliest, first_success + 7_200)
        _set_next_timestamp(rpc, setup, earliest, 24 + len(rows))
        execute = (
            _lifecycle_selector("lifecycle:executeTranche:{}".format(index))
            + _word(amount)
            + b"".join(_word(value) for value in min_out)
            + salt
        )
        pricing_execute = _lifecycle_selector("lifecycle:executeTranche:{}".format(index)) + hashlib.shake_256(
            "lifecycle:executeTranche:{}:pricing".format(index).encode()
        ).digest(224)
        send(
            "lifecycle:executeTranche:{}".format(index),
            execute,
            pricing_execute,
            "RUNTIME_HIGH_ENTROPY_UNKNOWN_BYTES",
            genesis,
        )
        executed += amount

    finalize = _lifecycle_selector("lifecycle:seedAndLockAndFinalize")
    send("lifecycle:seedAndLockAndFinalize", finalize, finalize, "EXACT", seed)
    if len(rows) != len(expected_actions):
        raise GasCollectionError("lifecycle rehearsal transaction count mismatch")
    return rows


def _rehearsal_archive(
    target_records: Sequence[Mapping[str, Any]],
    target_setup_records: Sequence[Mapping[str, Any]],
    shadow_records: Sequence[Mapping[str, Any]],
    shadow_setup_records: Sequence[Mapping[str, Any]],
    shadow_binding: Mapping[str, Any],
    target_deployment_sha: str,
    shadow_deployment_sha: str,
    lifecycle_count: int,
) -> Dict[str, Any]:
    if len(target_records) != 145 or len(shadow_records) != 145 + 3 * lifecycle_count:
        raise GasCollectionError("target/shadow rehearsal raw RPC record count mismatch")
    return {
        "archiveType": REHEARSAL_ARCHIVE_TYPE,
        "schemaVersion": 1,
        "status": "PASS",
        "source": "exact-target-deployment-plus-gas-only-shadow-lifecycle-rpc",
        "chainId": 4663,
        "lifecycleChainId": LIFECYCLE_REHEARSAL_CHAIN_ID,
        "targetDeploymentReceiptSha256": target_deployment_sha,
        "shadowDeploymentReceiptSha256": shadow_deployment_sha,
        "targetDeploymentTransactionCount": 24,
        "lifecycleTransactionCount": lifecycle_count,
        "shadowLifecycleBinding": dict(shadow_binding),
        "targetDeployment": {
            "setupRecords": [dict(value) for value in target_setup_records],
            "records": [dict(value) for value in target_records],
        },
        "shadowLifecycle": {
            "setupRecords": [dict(value) for value in shadow_setup_records],
            "records": [dict(value) for value in shadow_records],
        },
    }


def _capture_orbit(
    JsonRpcClient: Any,
    *,
    transactions: List[Dict[str, Any]],
    payers: Mapping[str, Mapping[str, Any]],
    target_deployment: Mapping[str, Any],
    shadow_deployment: Mapping[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    rpc = JsonRpcClient(ROBINHOOD_MAINNET_RPC)
    chain = rpc.record("eth_chainId", [])
    if _rpc_quantity(chain, "Orbit chainId") != 4663:
        raise GasCollectionError("Orbit RPC returned the wrong chain")
    block = rpc.record("eth_getBlockByNumber", ["finalized", False])
    if not isinstance(block, dict):
        raise GasCollectionError("Orbit finalized block is missing")
    block_number = _rpc_quantity(block.get("number"), "Orbit block number")
    block_hash = _hash(block.get("hash"), "Orbit block hash")
    block_timestamp = _rpc_quantity(block.get("timestamp"), "Orbit block timestamp")
    block_base_fee = _rpc_quantity(block.get("baseFeePerGas"), "Orbit base fee")
    gas_price = _rpc_quantity(rpc.record("eth_gasPrice", []), "Orbit gas price")
    for role in ORBIT_NONCE_ROLES:
        observed = _rpc_quantity(
            rpc.record(
                "eth_getTransactionCount",
                [payers[role]["address"], {"blockHash": block_hash}],
            ),
            "Orbit payer nonce",
        )
        if observed != int(payers[role]["startNonce"]):
            raise GasCollectionError("Orbit payer nonce differs from content-addressed request")

    node_base_fee: Optional[int] = None
    l1_base_fee: Optional[int] = None
    for tx in transactions:
        pricing_tx = dict(tx)
        if tx.get("phase") == "LIFECYCLE":
            target_contracts = _mapping(target_deployment.get("contracts"), "target contracts")
            shadow_contracts = _mapping(shadow_deployment.get("contracts"), "shadow contracts")
            for key in ("genesisEscrow", "liquiditySeedEscrow"):
                target_address = _address(_mapping(target_contracts.get(key), key).get("address"), key)
                shadow_address = _address(_mapping(shadow_contracts.get(key), key).get("address"), key)
                if _address(tx.get("to"), "shadow lifecycle target") == shadow_address:
                    pricing_tx["to"] = target_address
        call = {
            "from": tx["from"],
            "to": NODE_INTERFACE,
            "data": _node_interface_l1_calldata(pricing_tx),
            "value": hex(int(tx["valueWei"])),
        }
        raw_result = rpc.record("eth_call", [call, {"blockHash": block_hash}])
        raw = _hex_bytes(raw_result, "NodeInterface response")
        if len(raw) != 96:
            raise GasCollectionError("NodeInterface response must contain exactly three words")
        poster = int.from_bytes(raw[:32], "big")
        observed_node_base = int.from_bytes(raw[32:64], "big")
        observed_l1_base = int.from_bytes(raw[64:96], "big")
        if observed_node_base == 0:
            raise GasCollectionError("NodeInterface base fee must be nonzero")
        if node_base_fee is None:
            node_base_fee = observed_node_base
            l1_base_fee = observed_l1_base
        elif node_base_fee != observed_node_base or l1_base_fee != observed_l1_base:
            raise GasCollectionError("NodeInterface pricing tuple changed within one pinned context")
        tx["posterGasUnits"] = str(poster)
        tx["posterEvidenceSha256"] = rpc.records[-1]["responseSha256"]
    if node_base_fee is None or l1_base_fee is None:
        raise GasCollectionError("Orbit pricing did not process any transactions")
    pricing = {
        "rpcUrl": ROBINHOOD_MAINNET_RPC,
        "nodeInterface": NODE_INTERFACE,
        "pricingBlockTag": "finalized",
        "ethGasPriceWei": str(gas_price),
        "blockBaseFeePerGasWei": str(block_base_fee),
        "configuredL2GasPriceWei": str(max(gas_price, block_base_fee)),
        "nodeInterfaceBaseFeeWei": str(node_base_fee),
        "l1BaseFeeEstimateWei": str(l1_base_fee),
        "pricingBlockNumber": block_number,
        "pricingBlockHash": block_hash,
        "pricingBlockTimestamp": block_timestamp,
    }
    archive = {
        "archiveType": ORBIT_ARCHIVE_TYPE,
        "schemaVersion": 1,
        "status": "PASS",
        "source": "robinhood-mainnet-node-interface",
        "chainId": 4663,
        "rpcUrl": ROBINHOOD_MAINNET_RPC,
        "transactionCount": len(transactions),
        "records": [dict(value) for value in rpc.records],
    }
    return archive, pricing


def collect_operational_gas(
    request: Mapping[str, Any], *, repo_root: Path, output_dir: Path
) -> Dict[str, Any]:
    if set(request) != {
        "requestType",
        "schemaVersion",
        "chainId",
        "references",
        "expectedPayers",
    }:
        raise GasCollectionError("operational gas collection request fields are not exact")
    if (
        request.get("requestType") != COLLECTION_REQUEST_TYPE
        or request.get("schemaVersion") != 1
        or request.get("chainId") != 4663
    ):
        raise GasCollectionError("operational gas collection request header is invalid")
    root = repo_root.resolve()
    references_raw = _mapping(request.get("references"), "collection references")
    reference_keys = set(references_raw)
    if reference_keys != BASE_REFERENCE_KEYS:
        raise GasCollectionError("operational gas collection references are not exact")
    references: Dict[str, Dict[str, str]] = {}
    artifacts: Dict[str, Dict[str, Any]] = {}
    paths: Dict[str, Path] = {}
    for key in sorted(reference_keys):
        reference, path, payload = _safe_artifact(root, references_raw[key], key)
        references[key] = reference
        paths[key] = path
        artifacts[key] = payload
    deployment = artifacts["deploymentPlan"]
    deployment_sha = references["deploymentPlan"]["sha256"]
    shadow_deployment = artifacts["shadowDeploymentPlan"]
    shadow_deployment_sha = references["shadowDeploymentPlan"]["sha256"]
    policy = CapacityPolicy.parse(artifacts["capacityPolicy"])
    payers = _expected_payers(request, deployment)
    if _expected_payers(request, shadow_deployment) != payers:
        raise GasCollectionError("shadow payer plan differs from the target request")

    JsonRpcClient, LocalAnvilDeployment = _task10_module(root)
    with LocalAnvilDeployment(
        paths["deploymentPlan"],
        paths["deploymentBuildInfo"],
        repo_root=root,
        manifest_path=paths["deploymentBytecodeManifest"],
    ) as session:
        deployment_rows = _deployment_rows(session)
        target_setup = _SetupRecorder(session.rpc).export()
        target_records = deepcopy(session.rpc.records)
    with LocalAnvilDeployment(
        paths["shadowDeploymentPlan"],
        paths["deploymentBuildInfo"],
        repo_root=root,
        manifest_path=paths["deploymentBytecodeManifest"],
    ) as shadow_session:
        shadow_setup = _SetupRecorder(shadow_session.rpc)
        lifecycle_rows = _record_lifecycle(
            shadow_session,
            deployment=shadow_deployment,
            payers=payers,
            setup=shadow_setup,
        )
        transactions = deployment_rows + lifecycle_rows
        shadow_binding = _build_shadow_lifecycle_binding(
            deployment,
            shadow_deployment,
            deployment_sha,
            shadow_deployment_sha,
            transactions,
        )
        rehearsal_archive = _rehearsal_archive(
            target_records,
            target_setup,
            shadow_session.rpc.records,
            shadow_setup.export(),
            shadow_binding,
            deployment_sha,
            shadow_deployment_sha,
            len(lifecycle_rows),
        )

    orbit_archive, pricing = _capture_orbit(
        JsonRpcClient,
        transactions=transactions,
        payers=payers,
        target_deployment=deployment,
        shadow_deployment=shadow_deployment,
    )
    output = output_dir.resolve()
    try:
        output.relative_to(root)
    except ValueError as exc:
        raise GasCollectionError("collector output must stay inside repo_root") from exc
    if output.exists():
        raise GasCollectionError("collector output directory must not already exist")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".capacity-gas-stage-", dir=output.parent))
    try:
        rehearsal_ref = _stage_json(
            staging / "operational-gas-rehearsal-rpc.json",
            output / "operational-gas-rehearsal-rpc.json",
            rehearsal_archive,
            root,
        )
        orbit_ref = _stage_json(
            staging / "operational-gas-orbit-rpc.json",
            output / "operational-gas-orbit-rpc.json",
            orbit_archive,
            root,
        )
        lifecycle_count = len(lifecycle_rows)
        evidence = {
            "evidenceType": GAS_EVIDENCE_TYPE,
            "schemaVersion": 1,
            "status": "PASS",
            "source": "exact-target-deployment-plus-gas-only-shadow-lifecycle-and-pinned-orbit-rpc",
            "chainId": 4663,
            "lifecycleChainId": LIFECYCLE_REHEARSAL_CHAIN_ID,
            "shadowLifecycleBinding": shadow_binding,
            "snapshotBlock": pricing["pricingBlockNumber"],
            "snapshotBlockHash": pricing["pricingBlockHash"],
            "snapshotTimestamp": pricing["pricingBlockTimestamp"],
            "deploymentReceiptSha256": deployment_sha,
            "payers": deepcopy(payers),
            "deploymentTransactionCount": 24,
            "lifecycleTransactionCount": lifecycle_count,
            "transactionCount": len(transactions),
            "pricing": pricing,
            "transactions": transactions,
            "statefulRehearsalArchive": rehearsal_ref,
            "orbitRpcArchive": orbit_ref,
            "reproduceCommand": "python3 -m scanner.metf.capacity_gas --content-addressed-input release/operational-gas-collection-request.json --output-dir release/evidence/4663/<testedCommit>/capacity/<run>",
        }
        # The collector does not trust its own PASS label. Replay both raw
        # archives before any final-path artifact becomes visible.
        summary, reserve = validate_founder_gas_evidence(
            evidence,
            stateful_rehearsal_archive=rehearsal_archive,
            orbit_rpc_archive=orbit_archive,
            deployment_receipt=deployment,
            deployment_receipt_sha256=deployment_sha,
            shadow_deployment_receipt=shadow_deployment,
            shadow_deployment_receipt_sha256=shadow_deployment_sha,
            snapshot_block=pricing["pricingBlockNumber"],
            snapshot_hash=pricing["pricingBlockHash"],
            snapshot_timestamp=pricing["pricingBlockTimestamp"],
            policy=policy,
        )
        evidence_ref = _stage_json(
            staging / "configured-operational-gas-evidence.json",
            output / "configured-operational-gas-evidence.json",
            evidence,
            root,
        )
        predeploy_request = {
            "requestType": "metf.phase0.predeploy-operational-reserve-request",
            "schemaVersion": 1,
            "chainId": 4663,
            "snapshot": {
                "blockNumber": pricing["pricingBlockNumber"],
                "blockHash": pricing["pricingBlockHash"],
                "timestamp": pricing["pricingBlockTimestamp"],
                "finality": {
                    "tag": "finalized",
                    "blockNumber": pricing["pricingBlockNumber"],
                    "blockHash": pricing["pricingBlockHash"],
                },
            },
            "expiresAt": str(pricing["pricingBlockTimestamp"] + policy.freshness_seconds),
            "policyIdentity": {
                "schemaVersion": 1,
                "policyType": "metf.phase0.capacity-policy",
                "sha256": references["capacityPolicy"]["sha256"],
            },
            "deploymentPlanIdentity": _deployment_plan_identity(deployment),
            "sourceReplayIdentity": _source_replay_identity(deployment),
            "toolchain": dict(PREDEPLOY_TOOLCHAIN),
            "references": {
                "capacityPolicy": references["capacityPolicy"],
                "deploymentPlan": references["deploymentPlan"],
                "shadowDeploymentPlan": references["shadowDeploymentPlan"],
                "deploymentBuildInfo": references["deploymentBuildInfo"],
                "founderGasEvidence": evidence_ref,
            },
        }
        request_ref = _stage_json(
            staging / "predeploy-reserve-request.json",
            output / "predeploy-reserve-request.json",
            predeploy_request,
            root,
        )
        os.replace(staging, output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {
        "status": "PASS",
        "evidence": evidence_ref,
        "predeployRequest": request_ref,
        "transactionCount": len(transactions),
        "gasEvidence": summary,
        "configuredValidatedOperationalReserve": _decimalize_ints(reserve),
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--content-addressed-input", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    root = args.repo_root.resolve()
    try:
        input_path = args.content_addressed_input.resolve()
        input_path.relative_to(root)
        request = _strict_json(input_path.read_bytes(), "operational gas collection request")
        result = collect_operational_gas(request, repo_root=root, output_dir=args.output_dir)
    except (CapacityValidationError, OSError, ValueError) as exc:
        print("operational gas collection error: {}".format(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
