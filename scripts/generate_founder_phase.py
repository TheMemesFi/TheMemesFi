#!/usr/bin/env python3
"""Prepare and finalize a fresh, resumable Founder phase authorization.

`prepare` reads authenticated evidence, pins live state to its block, derives
the exact transaction suffix and emits the digest for hardware signing.
`finalize` only inserts the public signature and runs the complete validator.
Neither command signs, broadcasts or accepts a private key.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from founder_phase_runtime import (
    ROBINHOOD_MAINNET_RPC,
    PhaseRuntimeError,
    calldata_sha256,
    capacity_calldata,
    collect_completed_prefix,
    collect_state_calls,
    commit_tranche_calldata,
    execute_tranche_calldata,
    genesis_quote_calldata,
    plan_completed_projection,
    rpc_client,
    selector,
    state_bytes32,
    state_uint,
    tranche_commitment,
    validate_phase_runtime_receipt,
)
from json_schema import load_json
from validate_founder_input import _file_sha256, _mapping
from validate_founder_phase import (
    EXPECTED_EVIDENCE,
    _bound_gas_transactions,
    _canonical_row_specs,
    _expected_transaction_ids,
    _runtime_contracts,
    _safe_bound_json,
    phase_authorization_digest,
    phase_plan_digest,
    validate_founder_phase_plan,
)


ROOT = Path(__file__).resolve().parent.parent


class PhaseGeneratorError(ValueError):
    pass


def _utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _timestamp(value: str, label: str) -> int:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise PhaseGeneratorError("{} must be exact UTC".format(label)) from exc
    return int(parsed.timestamp())


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    if path.is_symlink():
        raise PhaseGeneratorError("output must not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _repo_relative(path: Path, root: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise PhaseGeneratorError("phase evidence must live inside the repository") from exc


def _signature_file(path: Optional[Path]) -> Optional[str]:
    if path is None:
        return None
    if path.is_symlink() or not path.is_file():
        raise PhaseGeneratorError("signature file is missing or symlinked")
    value = path.read_text(encoding="utf-8").strip()
    if not value.startswith("0x") or len(value) != 132:
        raise PhaseGeneratorError("signature file must contain one 65-byte hex signature")
    try:
        bytes.fromhex(value[2:])
    except ValueError as exc:
        raise PhaseGeneratorError("signature file is not hex") from exc
    return value


def _capacity_snapshot(capacity: Mapping[str, Any]) -> Dict[str, Any]:
    snapshot = _mapping(capacity.get("snapshot"), "capacity snapshot")
    return {
        "blockNumber": int(snapshot.get("blockNumber")),
        "blockHash": snapshot.get("blockHash"),
        "timestamp": int(snapshot.get("timestamp")),
    }


def _predeploy_snapshot(predeploy: Mapping[str, Any]) -> Dict[str, Any]:
    snapshot = _mapping(predeploy.get("snapshot"), "predeploy snapshot")
    return {
        "blockNumber": int(snapshot.get("blockNumber")),
        "blockHash": snapshot.get("blockHash"),
        "timestamp": int(snapshot.get("timestamp")),
    }


def _evidence_binding(kind: str, path: Path, observed: int, expires: int, root: Path) -> Dict[str, Any]:
    return {
        "kind": kind,
        "file": _repo_relative(path, root),
        "sha256": _file_sha256(path, kind),
        "observedAt": _utc(observed),
        "expiresAt": _utc(expires),
    }


def _gas_rows(
    phase: str,
    second_evidence: Mapping[str, Any],
    *,
    deployment_intent_sha: str,
    repo_root: Path,
) -> Sequence[Mapping[str, Any]]:
    if phase == "DEPLOYMENT":
        predeploy = second_evidence
    else:
        bindings = _mapping(second_evidence.get("bindings"), "capacity bindings")
        _, predeploy = _safe_bound_json(
            repo_root,
            bindings.get("predeployOperationalReserve"),
            "capacity predeploy reserve",
        )
    return _bound_gas_transactions(
        predeploy,
        repo_root=repo_root,
        deployment_intent_sha256=deployment_intent_sha,
    )


def _new_row(
    tx_id: str,
    role: str,
    signer: str,
    target: Optional[str],
    value: str,
    data: str,
) -> Dict[str, Any]:
    return {
        "id": tx_id,
        "signerRole": role,
        "signer": signer,
        "nonce": 0,
        "to": target,
        "valueWei": value,
        "data": data,
        "calldataSha256": calldata_sha256(data),
    }


def _phase_rows(
    *,
    phase: str,
    phase_instance: str,
    execution_mode: str,
    roles: Mapping[str, Any],
    relayer: Optional[str],
    contracts: Mapping[str, Any],
    capacity: Mapping[str, Any],
    capacity_signature: Optional[str],
    gas_rows: Sequence[Mapping[str, Any]],
    state_receipt: Mapping[str, Any],
    rpc_call: Any,
    block_tag: str,
    resume_runtime: Optional[Mapping[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    by_sequence = {int(row["sequence"]): row for row in gas_rows}
    if execution_mode == "EXPIRE_COMMITMENT":
        if phase != "TRANCHE" or relayer is None:
            raise PhaseGeneratorError("EXPIRE_COMMITMENT requires TRANCHE and --relayer")
        suffix = phase_instance.rsplit("_", 1)[-1]
        return (
            [
                _new_row(
                    "T{}X".format(suffix),
                    "relayer",
                    relayer,
                    str(contracts["genesisEscrow"]),
                    "0",
                    "0x" + selector("expireTranche()").hex(),
                )
            ],
            None,
            None,
        )

    shell = {"phase": phase, "phaseInstance": phase_instance, "executionMode": "NORMAL"}
    ids = _expected_transaction_ids(shell)
    specs = _canonical_row_specs(shell)
    rows: List[Dict[str, Any]] = []
    capacity_authorization: Optional[Dict[str, Any]] = None
    tranche_detail: Optional[Dict[str, Any]] = None
    for tx_id, (sequence, _action) in zip(ids, specs):
        gas = _mapping(by_sequence[sequence], "gas transaction")
        role = "deployer"
        signer = str(roles["deployer"])
        if phase == "OPEN":
            role = "founder" if tx_id == "L01" else "opener"
            signer = str(roles[role])
        elif phase == "COMMIT":
            if relayer is None:
                raise PhaseGeneratorError("COMMIT requires --relayer")
            role, signer = "relayer", relayer
        elif phase == "TRANCHE":
            role, signer = "keeper", str(roles["keeper"])
        elif phase == "SEED":
            if relayer is None:
                raise PhaseGeneratorError("SEED requires --relayer")
            role, signer = "relayer", relayer
        target: Optional[str] = None if sequence == 1 else str(gas.get("to"))
        value = str(gas.get("valueWei"))
        data = str(gas.get("calldata"))
        rows.append(_new_row(tx_id, role, signer, target, value, data))

    if phase in ("OPEN", "COMMIT"):
        if capacity_signature is None:
            raise PhaseGeneratorError("OPEN/COMMIT requires --capacity-signature-file")
        receipt_data = _mapping(capacity.get("receiptData"), "capacity receiptData")
        dynamic_id = "L02" if phase == "OPEN" else "L03"
        action = "open" if phase == "OPEN" else "commit"
        dynamic = next(row for row in rows if row["id"] == dynamic_id)
        dynamic["data"] = capacity_calldata(action, receipt_data, capacity_signature)
        dynamic["calldataSha256"] = calldata_sha256(dynamic["data"])
        capacity_authorization = {
            "receiptData": dict(receipt_data),
            "eip712Digest": capacity.get("eip712Digest"),
            "signature": capacity_signature,
            "capacitySigner": roles["capacitySigner"],
        }

    if phase == "TRANCHE":
        index = int(phase_instance.rsplit("_", 1)[-1]) - 1
        nonce = state_uint(state_receipt, "genesis.trancheNonce")
        executed = state_uint(state_receipt, "genesis.totalExecutedETH")
        basket_budget = state_uint(state_receipt, "genesis.basketBudget")
        remaining = basket_budget - executed
        if resume_runtime is not None:
            previous = _mapping(resume_runtime.get("tranche"), "resume tranche")
            amount = int(str(previous.get("amount")))
            min_out = [int(str(value)) for value in previous.get("minOut", [])]
            salt = str(previous.get("salt"))
        else:
            max_tranche = basket_budget // 10
            max_tranche -= max_tranche % 5
            amount = remaining if index == 9 else min(remaining, max_tranche)
            if amount <= 0 or amount % 5:
                raise PhaseGeneratorError("derived tranche amount is not executable")
            zero_data = genesis_quote_calldata([0, 0, 0, 0, 0])
            zero_result = rpc_call(
                "eth_call",
                [
                    {
                        "from": contracts["genesisEscrow"],
                        "to": contracts["zapRouter"],
                        "data": zero_data,
                        "value": hex(amount),
                    },
                    block_tag,
                ],
            )
            raw = bytes.fromhex(str(zero_result)[2:])
            if len(raw) != 160:
                raise PhaseGeneratorError("five-leg quote did not return five words")
            outputs = [int.from_bytes(raw[i * 32 : (i + 1) * 32], "big") for i in range(5)]
            leg = amount // 5
            min_out = []
            for leg_index, output in enumerate(outputs):
                reference = state_uint(
                    state_receipt, "genesis.referenceRateX18.{}".format(leg_index)
                )
                minimum = max(output * 97 // 100, leg * reference * 97 // 10**20)
                if minimum == 0 or minimum > output:
                    raise PhaseGeneratorError("fresh route quote is below the Genesis reference floor")
                min_out.append(minimum)
            salt = "0x" + secrets.token_bytes(32).hex()
        route_hash = state_bytes32(state_receipt, "genesis.routeHash")
        commitment = tranche_commitment(
            genesis=str(contracts["genesisEscrow"]),
            route_hash=route_hash,
            tranche_nonce=nonce,
            total_executed=executed,
            amount=amount,
            min_out=min_out,
            salt=salt,
        )
        suffix = "{:02d}".format(index + 1)
        commit_row = next(row for row in rows if row["id"] == "T{}C".format(suffix))
        execute_row = next(row for row in rows if row["id"] == "T{}E".format(suffix))
        commit_row["data"] = commit_tranche_calldata(commitment)
        commit_row["calldataSha256"] = calldata_sha256(commit_row["data"])
        execute_row["data"] = execute_tranche_calldata(amount, min_out, salt)
        execute_row["calldataSha256"] = calldata_sha256(execute_row["data"])
        quote_data = genesis_quote_calldata(min_out)
        quote_result = rpc_call(
            "eth_call",
            [
                {
                    "from": contracts["genesisEscrow"],
                    "to": contracts["zapRouter"],
                    "data": quote_data,
                    "value": hex(amount),
                },
                block_tag,
            ],
        )
        tranche_detail = {
            "index": index,
            "trancheNonce": str(nonce),
            "totalExecutedETH": str(executed),
            "amount": str(amount),
            "minOut": [str(value) for value in min_out],
            "salt": salt,
            "commitment": commitment,
            "quoteCall": {
                "label": "zap.executeGenesisBasket",
                "to": contracts["zapRouter"],
                "data": quote_data,
                "valueWei": str(amount),
                "result": quote_result,
            },
        }
    return rows, capacity_authorization, tranche_detail


def prepare(args: argparse.Namespace) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    root = args.repo_root.resolve()
    phase = args.phase
    instance = args.phase_instance
    expected_kinds = EXPECTED_EVIDENCE[phase][:2]
    if args.evidence_root.is_symlink() or not args.evidence_root.is_dir():
        raise PhaseGeneratorError("external evidence root is missing or symlinked")
    evidence_root = args.evidence_root.resolve()
    first_path = args.first_evidence.resolve()
    second_path = args.second_evidence.resolve()
    _repo_relative(first_path, evidence_root)
    _repo_relative(second_path, evidence_root)
    _repo_relative(args.runtime_output, evidence_root)
    first = _mapping(load_json(first_path, expected_kinds[0]), expected_kinds[0])
    second = _mapping(load_json(second_path, expected_kinds[1]), expected_kinds[1])
    founder_path = args.founder_input.resolve()
    intent_path = args.deployment_intent_receipt.resolve()
    deployment_path = args.deployment_receipt.resolve()
    founder = _mapping(load_json(founder_path, "Founder input"), "Founder input")
    intent = _mapping(load_json(intent_path, "deployment intent"), "deployment intent")
    deployment = _mapping(load_json(deployment_path, "deployment receipt"), "deployment receipt")
    roles = _mapping(founder.get("roles"), "Founder roles")
    intent_sha = _file_sha256(intent_path, "deployment intent")
    deployment_sha = _file_sha256(deployment_path, "deployment receipt")
    active_deployment = intent if phase == "DEPLOYMENT" else deployment
    active_deployment_sha = intent_sha if phase == "DEPLOYMENT" else deployment_sha
    contracts = _runtime_contracts(active_deployment)
    capacity = {} if phase == "DEPLOYMENT" else second
    snapshot = _predeploy_snapshot(second) if phase == "DEPLOYMENT" else _capacity_snapshot(second)
    block_tag = hex(snapshot["blockNumber"])
    rpc = rpc_client()
    block = _mapping(rpc("eth_getBlockByNumber", [block_tag, False]), "snapshot block")
    if str(block.get("hash")).lower() != str(snapshot["blockHash"]).lower():
        raise PhaseGeneratorError("authenticated snapshot is no longer canonical")
    state_calls = [] if phase == "DEPLOYMENT" else collect_state_calls(
        contracts, capacity, block_tag=block_tag, rpc_call=rpc
    )
    state_shell = {"stateCalls": state_calls}
    gas_rows = _gas_rows(
        phase,
        second,
        deployment_intent_sha=intent_sha,
        repo_root=root,
    )
    resume_runtime = None
    if args.resume_runtime is not None:
        resume_runtime = _mapping(load_json(args.resume_runtime, "resume runtime"), "resume runtime")
    rows, capacity_authorization, tranche_detail = _phase_rows(
        phase=phase,
        phase_instance=instance,
        execution_mode=args.execution_mode,
        roles=roles,
        relayer=args.relayer,
        contracts=contracts,
        capacity=capacity,
        capacity_signature=_signature_file(args.capacity_signature_file),
        gas_rows=gas_rows,
        state_receipt=state_shell,
        rpc_call=rpc,
        block_tag=block_tag,
        resume_runtime=resume_runtime,
    )
    completed_ids = [row["id"] for row in rows[: len(args.completed_tx)]]
    completed = collect_completed_prefix(
        completed_ids,
        args.completed_tx,
        snapshot_block=snapshot["blockNumber"],
        rpc_call=rpc,
    )
    if resume_runtime is not None:
        old_rows = resume_runtime.get("transactions")
        if not isinstance(old_rows, list) or len(old_rows) != len(rows):
            raise PhaseGeneratorError("resume runtime transaction inventory differs")
        for index in range(len(completed)):
            rows[index] = dict(_mapping(old_rows[index], "resume transaction"))
    for index, done in enumerate(completed):
        for key in ("signer", "nonce", "to", "valueWei", "data", "calldataSha256"):
            rows[index][key] = done[key]
    next_nonce: Dict[str, int] = {}
    for row in rows[len(completed) :]:
        signer = str(row["signer"]).lower()
        if signer not in next_nonce:
            next_nonce[signer] = int(str(rpc("eth_getTransactionCount", [signer, block_tag])), 16)
        row["nonce"] = next_nonce[signer]
        next_nonce[signer] += 1

    first_sha = _file_sha256(first_path, expected_kinds[0])
    second_sha = _file_sha256(second_path, expected_kinds[1])
    runtime = {
        "receiptType": "metf.phase0.founder-phase-runtime",
        "schemaVersion": 1,
        "chainId": 4663,
        "phase": phase,
        "phaseInstance": instance,
        "executionMode": args.execution_mode,
        "deploymentReceiptSha256": active_deployment_sha,
        "boundEvidenceSha256": [first_sha, second_sha],
        "rpcUrl": ROBINHOOD_MAINNET_RPC,
        "snapshot": snapshot,
        "contracts": dict(contracts),
        "stateCalls": state_calls,
        "completedPrefix": completed,
        "transactions": rows,
        "capacityAuthorization": capacity_authorization,
        "tranche": tranche_detail,
    }
    validate_phase_runtime_receipt(
        runtime,
        phase=phase,
        phase_instance=instance,
        deployment_receipt_sha256=active_deployment_sha,
        bound_evidence_sha256=[first_sha, second_sha],
        contracts=contracts,
        capacity_receipt=capacity,
        capacity_signer=str(roles["capacitySigner"]),
        rpc_call=rpc,
    )
    _write_json(args.runtime_output.resolve(), runtime)
    observed = snapshot["timestamp"]
    expires = int(str(second.get("expiresAt"))) if phase == "DEPLOYMENT" else int(
        str(_mapping(second.get("receiptData"), "capacity receiptData").get("expiresAt"))
    )
    evidence = [
        _evidence_binding(expected_kinds[0], first_path, observed, expires, evidence_root),
        _evidence_binding(expected_kinds[1], second_path, observed, expires, evidence_root),
        _evidence_binding(
            "phaseRuntime", args.runtime_output.resolve(), observed, expires, evidence_root
        ),
    ]
    not_before = _timestamp(args.not_before, "notBefore")
    signed_at = _timestamp(args.signed_at, "signedAt")
    expires_at = _timestamp(args.expires_at, "expiresAt")
    if not observed <= signed_at <= not_before <= expires_at <= expires:
        raise PhaseGeneratorError("signing times are outside the authenticated evidence window")
    plan = {
        "planType": "metf.phase0.founder-phase-plan",
        "schemaVersion": 1,
        "mode": "production",
        "chainId": 4663,
        "phase": phase,
        "phaseInstance": instance,
        "executionMode": args.execution_mode,
        "founderInputSha256": _file_sha256(founder_path, "Founder input"),
        "deploymentIntentReceiptSha256": intent_sha,
        "deploymentReceiptSha256": deployment_sha,
        "notBefore": args.not_before,
        "expiresAt": args.expires_at,
        "evidence": evidence,
        "completedPrefix": plan_completed_projection(completed),
        "transactions": [],
        "planDigest": "0x" + "0" * 64,
        "authorization": {
            "signedAt": args.signed_at,
            "signer": roles["founder"],
            "signatureType": "EIP-191",
            "digest": "0x" + "0" * 64,
        },
    }
    evidence_hashes = [item["sha256"] for item in evidence]
    for sequence, row in enumerate(rows[len(completed) :], 1):
        plan["transactions"].append(
            {
                **dict(row),
                "sequence": sequence,
                "chainId": 4663,
                "evidenceSha256": evidence_hashes,
            }
        )
    plan["planDigest"] = phase_plan_digest(plan)
    plan["authorization"]["digest"] = phase_authorization_digest(plan)
    request_value = {
        "requestType": "metf.phase0.founder-phase-signing-request",
        "schemaVersion": 1,
        "status": "AWAITING_FOUNDER_SIGNATURE",
        "authorizationDigest": plan["authorization"]["digest"],
        "plan": plan,
    }
    _write_json(args.request_output.resolve(), request_value)
    return runtime, request_value


def finalize(args: argparse.Namespace) -> Dict[str, Any]:
    request_value = _mapping(load_json(args.request, "phase signing request"), "phase signing request")
    if set(request_value) != {
        "requestType",
        "schemaVersion",
        "status",
        "authorizationDigest",
        "plan",
    } or (
        request_value.get("requestType") != "metf.phase0.founder-phase-signing-request"
        or request_value.get("schemaVersion") != 1
        or request_value.get("status") != "AWAITING_FOUNDER_SIGNATURE"
    ):
        raise PhaseGeneratorError("phase signing request is not closed")
    plan = deepcopy(_mapping(request_value.get("plan"), "unsigned phase plan"))
    authorization = dict(_mapping(plan.get("authorization"), "unsigned authorization"))
    if "signature" in authorization:
        raise PhaseGeneratorError("signing request is already finalized")
    if request_value.get("authorizationDigest") != phase_authorization_digest(plan):
        raise PhaseGeneratorError("signing request digest changed")
    authorization["signature"] = _signature_file(args.signature_file)
    plan["authorization"] = authorization
    validate_founder_phase_plan(
        plan,
        founder_input_path=args.founder_input,
        deployment_intent_receipt_path=args.deployment_intent_receipt,
        deployment_receipt_path=args.deployment_receipt,
        release_manifest_path=args.release_manifest,
        repo_root=args.repo_root,
        evidence_root=args.evidence_root,
    )
    _write_json(args.output.resolve(), plan)
    return plan


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--repo-root", type=Path, default=ROOT)
    prepare_parser.add_argument("--evidence-root", type=Path, required=True)
    prepare_parser.add_argument("--phase", choices=tuple(EXPECTED_EVIDENCE), required=True)
    prepare_parser.add_argument("--phase-instance", required=True)
    prepare_parser.add_argument(
        "--execution-mode", choices=("NORMAL", "EXPIRE_COMMITMENT"), default="NORMAL"
    )
    prepare_parser.add_argument("--founder-input", type=Path, required=True)
    prepare_parser.add_argument("--deployment-intent-receipt", type=Path, required=True)
    prepare_parser.add_argument("--deployment-receipt", type=Path, required=True)
    prepare_parser.add_argument("--first-evidence", type=Path, required=True)
    prepare_parser.add_argument("--second-evidence", type=Path, required=True)
    prepare_parser.add_argument("--capacity-signature-file", type=Path)
    prepare_parser.add_argument("--completed-tx", action="append", default=[])
    prepare_parser.add_argument("--resume-runtime", type=Path)
    prepare_parser.add_argument("--relayer")
    prepare_parser.add_argument("--signed-at", required=True)
    prepare_parser.add_argument("--not-before", required=True)
    prepare_parser.add_argument("--expires-at", required=True)
    prepare_parser.add_argument("--runtime-output", type=Path, required=True)
    prepare_parser.add_argument("--request-output", type=Path, required=True)

    finalize_parser = sub.add_parser("finalize")
    finalize_parser.add_argument("--repo-root", type=Path, default=ROOT)
    finalize_parser.add_argument("--evidence-root", type=Path, required=True)
    finalize_parser.add_argument("--request", type=Path, required=True)
    finalize_parser.add_argument("--signature-file", type=Path, required=True)
    finalize_parser.add_argument("--founder-input", type=Path, required=True)
    finalize_parser.add_argument("--deployment-intent-receipt", type=Path, required=True)
    finalize_parser.add_argument("--deployment-receipt", type=Path, required=True)
    finalize_parser.add_argument("--release-manifest", type=Path, required=True)
    finalize_parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "prepare":
            _, request_value = prepare(args)
            print(
                json.dumps(
                    {
                        "status": request_value["status"],
                        "authorizationDigest": request_value["authorizationDigest"],
                        "request": str(args.request_output),
                    },
                    sort_keys=True,
                )
            )
        else:
            plan = finalize(args)
            print(
                json.dumps(
                    {
                        "status": "PASS",
                        "phase": plan["phase"],
                        "phaseInstance": plan["phaseInstance"],
                        "output": str(args.output),
                    },
                    sort_keys=True,
                )
            )
    except (OSError, ValueError, PhaseRuntimeError) as exc:
        print("Founder phase generation failed: {}".format(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
