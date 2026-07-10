#!/usr/bin/env python3
"""Block-pinned runtime evidence for Founder phase plans.

The Task-13 gas archive is a budget proof.  It is intentionally not treated as
an authorization source for nonces or high-entropy calldata.  This module
binds those values to a fresh Robinhood Mainnet block and replays every stored
JSON-RPC observation during validation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib import request

# Direct execution of scripts/generate_founder_phase.py puts only scripts/ on
# sys.path.  Add the checked-out project root before importing scanner so the
# documented operator command works without a test-only PYTHONPATH override.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hermetic_env import closed_environment
from json_schema import JsonSchemaError, validate_json_schema
from scanner.metf.capacity import capacity_receipt_digest
from scanner.metf.rpc import keccak256


RUNTIME_SCHEMA = ROOT / "config" / "founder-phase-runtime.schema.json"
ROBINHOOD_MAINNET_RPC = "https://rpc.mainnet.chain.robinhood.com"
EXPECTED_CAST_VERSION = "1.7.1"
EXPECTED_FOUNDRY_COMMIT = "4072e48705af9d93e3c0f6e29e93b5e9a40caed8"
RpcCall = Callable[[str, Sequence[Any]], Any]


class PhaseRuntimeError(ValueError):
    pass


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PhaseRuntimeError("{} must be an object".format(label))
    return value


def _address(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 42 or not value.startswith("0x"):
        raise PhaseRuntimeError("{} is not an address".format(label))
    try:
        bytes.fromhex(value[2:])
    except ValueError as exc:
        raise PhaseRuntimeError("{} is not an address".format(label)) from exc
    if int(value[2:], 16) == 0:
        raise PhaseRuntimeError("{} is zero".format(label))
    return value.lower()


def _hex_bytes(value: Any, label: str) -> bytes:
    if not isinstance(value, str) or not value.startswith("0x") or len(value) % 2 != 0:
        raise PhaseRuntimeError("{} is not canonical hex".format(label))
    try:
        return bytes.fromhex(value[2:])
    except ValueError as exc:
        raise PhaseRuntimeError("{} is not canonical hex".format(label)) from exc


def _quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise PhaseRuntimeError("{} is not an RPC quantity".format(label))
    try:
        parsed = int(value, 16)
    except ValueError as exc:
        raise PhaseRuntimeError("{} is not an RPC quantity".format(label)) from exc
    if parsed < 0:
        raise PhaseRuntimeError("{} is negative".format(label))
    return parsed


def _uint(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise PhaseRuntimeError("{} is not an integer".format(label))
    try:
        parsed = int(value)
    except ValueError as exc:
        raise PhaseRuntimeError("{} is not an integer".format(label)) from exc
    if parsed < 0 or str(parsed) != str(value):
        raise PhaseRuntimeError("{} is not a canonical unsigned integer".format(label))
    return parsed


def _word(value: int) -> bytes:
    if value < 0 or value >= 1 << 256:
        raise PhaseRuntimeError("ABI word is out of range")
    return value.to_bytes(32, "big")


def _address_word(value: str) -> bytes:
    return bytes(12) + bytes.fromhex(_address(value, "ABI address")[2:])


def selector(signature: str) -> bytes:
    return keccak256(signature.encode("ascii"))[:4]


def calldata_sha256(data: str) -> str:
    return hashlib.sha256(_hex_bytes(data, "calldata")).hexdigest()


def rpc_client(url: str = ROBINHOOD_MAINNET_RPC) -> RpcCall:
    if url != ROBINHOOD_MAINNET_RPC:
        raise PhaseRuntimeError("runtime RPC must be the canonical Robinhood Mainnet RPC")
    counter = {"value": 0}
    opener = request.build_opener(request.ProxyHandler({}))

    def call(method: str, params: Sequence[Any]) -> Any:
        counter["value"] += 1
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": counter["value"], "method": method, "params": list(params)},
            separators=(",", ":"),
        ).encode("utf-8")
        req = request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "mETF-founder-phase/1 (+https://github.com/thememeetf/meme-etf)",
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=30) as response:
                decoded = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise PhaseRuntimeError("Robinhood Mainnet RPC request failed") from exc
        if not isinstance(decoded, Mapping) or decoded.get("error") is not None or "result" not in decoded:
            raise PhaseRuntimeError("Robinhood Mainnet RPC returned an error")
        return decoded["result"]

    return call


def capacity_calldata(action: str, receipt_data: Mapping[str, Any], signature: str) -> str:
    if action not in ("open", "commit"):
        raise PhaseRuntimeError("capacity action is invalid")
    raw_signature = _hex_bytes(signature, "capacity signature")
    if len(raw_signature) != 65:
        raise PhaseRuntimeError("capacity signature must be 65 bytes")
    capacity_receipt_digest(receipt_data)
    fields = (
        _word(_uint(receipt_data.get("chainId"), "capacity chainId"))
        + _address_word(str(receipt_data.get("genesis")))
        + _hex_bytes(receipt_data.get("routesHash"), "capacity routesHash")
        + _hex_bytes(receipt_data.get("seedConfigHash"), "capacity seedConfigHash")
        + _word(_uint(receipt_data.get("snapshotBlock"), "capacity snapshotBlock"))
        + _word(_uint(receipt_data.get("snapshotTimestamp"), "capacity snapshotTimestamp"))
        + _word(_uint(receipt_data.get("cap"), "capacity cap"))
        + _word(_uint(receipt_data.get("founderNotional"), "capacity founderNotional"))
        + _word(_uint(receipt_data.get("expiresAt"), "capacity expiresAt"))
        + _word(_uint(receipt_data.get("nonce"), "capacity nonce"))
        + _word(11 * 32)
        + _word(65)
        + raw_signature
        + bytes(31)
    )
    return "0x" + (selector("{}((uint256,address,bytes32,bytes32,uint256,uint256,uint256,uint256,uint256,uint256),bytes)".format(action)) + fields).hex()


def decode_capacity_calldata(data: Any, action: str) -> Tuple[Dict[str, str], str]:
    raw = _hex_bytes(data, "capacity calldata")
    expected_selector = selector(
        "{}((uint256,address,bytes32,bytes32,uint256,uint256,uint256,uint256,uint256,uint256),bytes)".format(
            action
        )
    )
    if len(raw) != 4 + 15 * 32 or raw[:4] != expected_selector:
        raise PhaseRuntimeError("{} calldata ABI shape is invalid".format(action))
    body = raw[4:]
    words = [body[index : index + 32] for index in range(0, 12 * 32, 32)]
    if words[1][:12] != bytes(12):
        raise PhaseRuntimeError("{} calldata address padding is nonzero".format(action))
    if int.from_bytes(words[10], "big") != 11 * 32 or int.from_bytes(words[11], "big") != 65:
        raise PhaseRuntimeError("{} calldata dynamic offset is invalid".format(action))
    if body[12 * 32 + 65 :] != bytes(31):
        raise PhaseRuntimeError("{} calldata signature padding is nonzero".format(action))
    decoded = {
        "chainId": str(int.from_bytes(words[0], "big")),
        "genesis": "0x" + words[1][-20:].hex(),
        "routesHash": "0x" + words[2].hex(),
        "seedConfigHash": "0x" + words[3].hex(),
        "snapshotBlock": str(int.from_bytes(words[4], "big")),
        "snapshotTimestamp": str(int.from_bytes(words[5], "big")),
        "cap": str(int.from_bytes(words[6], "big")),
        "founderNotional": str(int.from_bytes(words[7], "big")),
        "expiresAt": str(int.from_bytes(words[8], "big")),
        "nonce": str(int.from_bytes(words[9], "big")),
    }
    return decoded, "0x" + body[12 * 32 : 12 * 32 + 65].hex()


def verify_capacity_signature(address: str, digest: str, signature: str) -> None:
    cast = shutil.which("cast")
    if cast is None:
        raise PhaseRuntimeError("pinned cast executable is unavailable")
    identity = subprocess.run(
        [cast, "--version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=closed_environment(),
    )
    if (
        identity.returncode != 0
        or "cast Version: {}".format(EXPECTED_CAST_VERSION) not in identity.stdout
        or "Commit SHA: {}".format(EXPECTED_FOUNDRY_COMMIT) not in identity.stdout
    ):
        raise PhaseRuntimeError("cast does not match the pinned Foundry release")
    verified = subprocess.run(
        [cast, "wallet", "verify", "--no-hash", "--address", address, digest, signature],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=closed_environment(),
    )
    if verified.returncode != 0:
        raise PhaseRuntimeError("capacity signature does not recover the configured capacitySigner")


def tranche_commitment(
    *,
    genesis: str,
    route_hash: str,
    tranche_nonce: int,
    total_executed: int,
    amount: int,
    min_out: Sequence[int],
    salt: str,
) -> str:
    if len(min_out) != 5:
        raise PhaseRuntimeError("tranche minOut must contain five values")
    encoded = (
        _word(4663)
        + _address_word(genesis)
        + _hex_bytes(route_hash, "routeHash")
        + _word(tranche_nonce)
        + _word(total_executed)
        + _word(amount)
        + b"".join(_word(value) for value in min_out)
        + _hex_bytes(salt, "tranche salt")
    )
    return "0x" + keccak256(encoded).hex()


def commit_tranche_calldata(commitment: str) -> str:
    return "0x" + (selector("commitTranche(bytes32)") + _hex_bytes(commitment, "commitment")).hex()


def execute_tranche_calldata(amount: int, min_out: Sequence[int], salt: str) -> str:
    if len(min_out) != 5:
        raise PhaseRuntimeError("tranche minOut must contain five values")
    return "0x" + (
        selector("executeTranche(uint256,uint256[5],bytes32)")
        + _word(amount)
        + b"".join(_word(value) for value in min_out)
        + _hex_bytes(salt, "tranche salt")
    ).hex()


def genesis_quote_calldata(min_out: Sequence[int]) -> str:
    if len(min_out) != 5:
        raise PhaseRuntimeError("quote minOut must contain five values")
    return "0x" + (
        selector("executeGenesisBasket(uint256[5])") + b"".join(_word(value) for value in min_out)
    ).hex()


def _decode_word(result: Any, label: str) -> int:
    raw = _hex_bytes(result, label)
    if len(raw) != 32:
        raise PhaseRuntimeError("{} is not one ABI word".format(label))
    return int.from_bytes(raw, "big")


def _state_call_specs(
    contracts: Mapping[str, Any], capacity_receipt: Mapping[str, Any]
) -> Tuple[Tuple[str, str, str], ...]:
    genesis = str(contracts.get("genesisEscrow"))
    seed = str(contracts.get("liquiditySeedEscrow"))
    specs: List[Tuple[str, str, str]] = []
    for label, signature in (
        ("genesis.state", "state()"),
        ("genesis.routeHash", "routeHash()"),
        ("genesis.trancheNonce", "trancheNonce()"),
        ("genesis.totalCommittedETH", "totalCommittedETH()"),
        ("genesis.totalExecutedETH", "totalExecutedETH()"),
        ("genesis.basketBudget", "basketBudget()"),
        ("genesis.minExecutableTranche", "minExecutableTranche()"),
        ("genesis.pendingTrancheCommitment", "pendingTrancheCommitment()"),
        ("genesis.pendingTrancheBlock", "pendingTrancheBlock()"),
        ("genesis.windowEnd", "windowEnd()"),
        ("genesis.v2StartTimestamp", "v2StartTimestamp()"),
        ("genesis.v2EndTimestamp", "v2EndTimestamp()"),
        ("genesis.firstSuccessfulTrancheAt", "firstSuccessfulTrancheAt()"),
        ("genesis.lastSuccessfulTrancheAt", "lastSuccessfulTrancheAt()"),
        ("genesis.launchDeadline", "launchDeadline()"),
    ):
        specs.append((label, genesis, "0x" + selector(signature).hex()))
    for index in range(5):
        specs.append(
            (
                "genesis.referenceRateX18.{}".format(index),
                genesis,
                "0x" + (selector("referenceRateX18(uint256)") + _word(index)).hex(),
            )
        )
    receipt_data = capacity_receipt.get("receiptData")
    if isinstance(receipt_data, Mapping):
        nonce = _uint(receipt_data.get("nonce"), "capacity nonce")
        specs.append(
            (
                "genesis.usedReceiptNonce",
                genesis,
                "0x" + (selector("usedReceiptNonce(uint256)") + _word(nonce)).hex(),
            )
        )
    specs.append(("seed.prefundedETH", seed, "0x" + selector("prefundedETH()").hex()))
    return tuple(specs)


def collect_state_calls(
    contracts: Mapping[str, Any],
    capacity_receipt: Mapping[str, Any],
    *,
    block_tag: str,
    rpc_call: RpcCall,
) -> List[Dict[str, str]]:
    calls: List[Dict[str, str]] = []
    for label, target, data in _state_call_specs(contracts, capacity_receipt):
        result = rpc_call("eth_call", [{"to": target, "data": data, "value": "0x0"}, block_tag])
        _hex_bytes(result, "{} result".format(label))
        calls.append({"label": label, "to": target, "data": data, "valueWei": "0", "result": result})
    return calls


def _calls_by_label(receipt: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    calls = receipt.get("stateCalls")
    if not isinstance(calls, list):
        raise PhaseRuntimeError("runtime stateCalls are missing")
    by_label: Dict[str, Mapping[str, Any]] = {}
    for raw in calls:
        item = _mapping(raw, "runtime state call")
        label = str(item.get("label"))
        if label in by_label:
            raise PhaseRuntimeError("runtime state call label is duplicated")
        by_label[label] = item
    return by_label


def state_uint(receipt: Mapping[str, Any], label: str) -> int:
    call = _calls_by_label(receipt).get(label)
    if call is None:
        raise PhaseRuntimeError("runtime state call is missing: {}".format(label))
    return _decode_word(call.get("result"), label)


def state_bytes32(receipt: Mapping[str, Any], label: str) -> str:
    call = _calls_by_label(receipt).get(label)
    if call is None:
        raise PhaseRuntimeError("runtime state call is missing: {}".format(label))
    raw = _hex_bytes(call.get("result"), label)
    if len(raw) != 32:
        raise PhaseRuntimeError("{} is not bytes32".format(label))
    return "0x" + raw.hex()


def _tx_projection(tx: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "signer": str(tx.get("from")),
        "nonce": _quantity(tx.get("nonce"), "transaction nonce"),
        "to": tx.get("to"),
        "valueWei": str(_quantity(tx.get("value", "0x0"), "transaction value")),
        "data": str(tx.get("input")),
        "calldataSha256": calldata_sha256(str(tx.get("input"))),
    }


def collect_completed_prefix(
    ids: Sequence[str], transaction_hashes: Sequence[str], *, snapshot_block: int, rpc_call: RpcCall
) -> List[Dict[str, Any]]:
    if len(ids) != len(transaction_hashes):
        raise PhaseRuntimeError("completed transaction hash count does not match prefix")
    completed: List[Dict[str, Any]] = []
    for tx_id, tx_hash in zip(ids, transaction_hashes):
        tx = _mapping(rpc_call("eth_getTransactionByHash", [tx_hash]), "completed transaction")
        tx_receipt = _mapping(
            rpc_call("eth_getTransactionReceipt", [tx_hash]), "completed transaction receipt"
        )
        block_number = _quantity(tx_receipt.get("blockNumber"), "receipt block number")
        if block_number > snapshot_block:
            raise PhaseRuntimeError("completed transaction is newer than the runtime snapshot")
        projected = _tx_projection(tx)
        completed.append(
            {
                "id": tx_id,
                "transactionHash": tx_hash,
                "blockNumber": block_number,
                "blockHash": str(tx_receipt.get("blockHash")),
                "transactionIndex": _quantity(
                    tx_receipt.get("transactionIndex"), "receipt transaction index"
                ),
                "status": _quantity(tx_receipt.get("status"), "receipt status"),
                **projected,
            }
        )
    return completed


def validate_phase_runtime_receipt(
    receipt: Mapping[str, Any],
    *,
    phase: str,
    phase_instance: str,
    deployment_receipt_sha256: str,
    bound_evidence_sha256: Sequence[str],
    contracts: Mapping[str, Any],
    capacity_receipt: Mapping[str, Any],
    capacity_signer: str,
    rpc_call: Optional[RpcCall] = None,
    verify_signature: bool = True,
) -> None:
    try:
        validate_json_schema(receipt, RUNTIME_SCHEMA)
    except JsonSchemaError as exc:
        raise PhaseRuntimeError("phase runtime schema: {}".format(exc)) from exc
    if (
        receipt.get("phase") != phase
        or receipt.get("phaseInstance") != phase_instance
        or receipt.get("deploymentReceiptSha256") != deployment_receipt_sha256
        or receipt.get("boundEvidenceSha256") != list(bound_evidence_sha256)
    ):
        raise PhaseRuntimeError("phase runtime content binding differs")
    runtime_contracts = _mapping(receipt.get("contracts"), "runtime contracts")
    for name in ("genesisEscrow", "liquiditySeedEscrow", "zapRouter"):
        if _address(runtime_contracts.get(name), "runtime {}".format(name)) != _address(
            contracts.get(name), "deployment {}".format(name)
        ):
            raise PhaseRuntimeError("phase runtime contract mismatch: {}".format(name))

    rpc = rpc_client() if rpc_call is None else rpc_call
    snapshot = _mapping(receipt.get("snapshot"), "runtime snapshot")
    block_number = int(snapshot.get("blockNumber"))
    block_tag = hex(block_number)
    block = _mapping(rpc("eth_getBlockByNumber", [block_tag, False]), "runtime snapshot block")
    if (
        _quantity(block.get("number"), "snapshot block number") != block_number
        or str(block.get("hash")).lower() != str(snapshot.get("blockHash")).lower()
        or _quantity(block.get("timestamp"), "snapshot timestamp") != snapshot.get("timestamp")
    ):
        raise PhaseRuntimeError("phase runtime snapshot is not the canonical block")

    if phase != "DEPLOYMENT":
        expected_specs = _state_call_specs(runtime_contracts, capacity_receipt)
        calls = _calls_by_label(receipt)
        if tuple(calls) != tuple(spec[0] for spec in expected_specs):
            raise PhaseRuntimeError("phase runtime state-call inventory is not exact")
        for label, target, data in expected_specs:
            stored = calls[label]
            if (
                _address(stored.get("to"), "state call target") != _address(target, "expected target")
                or stored.get("data") != data
                or stored.get("valueWei") != "0"
            ):
                raise PhaseRuntimeError("phase runtime state-call request differs: {}".format(label))
            actual = rpc("eth_call", [{"to": target, "data": data, "value": "0x0"}, block_tag])
            if actual != stored.get("result"):
                raise PhaseRuntimeError("phase runtime state-call result differs: {}".format(label))
    elif receipt.get("stateCalls") != []:
        raise PhaseRuntimeError("DEPLOYMENT runtime state-call inventory must be empty")

    transactions = receipt.get("transactions")
    completed = receipt.get("completedPrefix")
    if not isinstance(transactions, list) or not isinstance(completed, list):
        raise PhaseRuntimeError("runtime transactions are missing")
    if len(completed) >= len(transactions):
        raise PhaseRuntimeError("a runtime receipt cannot authorize an already complete phase")
    for index, raw in enumerate(transactions):
        tx = _mapping(raw, "runtime transaction")
        if tx.get("calldataSha256") != calldata_sha256(str(tx.get("data"))):
            raise PhaseRuntimeError("runtime transaction calldata hash mismatch")
        if index < len(completed):
            done = _mapping(completed[index], "completed prefix")
            if done.get("id") != tx.get("id"):
                raise PhaseRuntimeError("completed prefix is not a strict phase prefix")
            chain_tx = _mapping(
                rpc("eth_getTransactionByHash", [done.get("transactionHash")]),
                "completed chain transaction",
            )
            chain_receipt = _mapping(
                rpc("eth_getTransactionReceipt", [done.get("transactionHash")]),
                "completed chain receipt",
            )
            projection = _tx_projection(chain_tx)
            expected_done = {
                "id": tx.get("id"),
                "transactionHash": done.get("transactionHash"),
                "blockNumber": _quantity(chain_receipt.get("blockNumber"), "receipt block"),
                "blockHash": chain_receipt.get("blockHash"),
                "transactionIndex": _quantity(
                    chain_receipt.get("transactionIndex"), "receipt transaction index"
                ),
                "status": _quantity(chain_receipt.get("status"), "receipt status"),
                **projection,
            }
            if dict(done) != expected_done or expected_done["blockNumber"] > block_number:
                raise PhaseRuntimeError("completed prefix receipt is not canonical")
            for key in ("signer", "nonce", "to", "valueWei", "data", "calldataSha256"):
                if done.get(key) != tx.get(key):
                    raise PhaseRuntimeError("completed prefix differs from runtime transaction")

    next_nonce: Dict[str, int] = {}
    for raw in transactions[len(completed) :]:
        tx = _mapping(raw, "remaining runtime transaction")
        signer = _address(tx.get("signer"), "remaining transaction signer")
        if signer not in next_nonce:
            next_nonce[signer] = _quantity(
                rpc("eth_getTransactionCount", [signer, block_tag]),
                "pinned signer nonce",
            )
        if tx.get("nonce") != next_nonce[signer]:
            raise PhaseRuntimeError("remaining transaction nonce is not pinned to chain state")
        next_nonce[signer] += 1

    authorization = receipt.get("capacityAuthorization")
    if phase in ("OPEN", "COMMIT"):
        auth = _mapping(authorization, "capacity authorization")
        receipt_data = _mapping(capacity_receipt.get("receiptData"), "capacity receiptData")
        if auth.get("receiptData") != receipt_data:
            raise PhaseRuntimeError("runtime capacity data differs from fresh capacity receipt")
        digest = capacity_receipt_digest(receipt_data)
        if (
            auth.get("eip712Digest") != digest
            or capacity_receipt.get("eip712Digest") != digest
            or _address(auth.get("capacitySigner"), "runtime capacity signer")
            != _address(capacity_signer, "configured capacity signer")
        ):
            raise PhaseRuntimeError("runtime capacity digest or signer differs")
        action = "open" if phase == "OPEN" else "commit"
        dynamic_id = "L02" if phase == "OPEN" else "L03"
        row = next((_mapping(item, "capacity transaction") for item in transactions if item.get("id") == dynamic_id), None)
        if row is None:
            raise PhaseRuntimeError("runtime capacity transaction is missing")
        decoded, signature = decode_capacity_calldata(row.get("data"), action)
        normalized_receipt_data = {
            key: (
                str(value).lower()
                if key in {"genesis", "routesHash", "seedConfigHash"}
                else str(value)
            )
            for key, value in receipt_data.items()
        }
        if decoded != normalized_receipt_data or signature.lower() != str(auth.get("signature")).lower():
            raise PhaseRuntimeError("runtime capacity calldata differs from receipt/signature")
        if verify_signature:
            verify_capacity_signature(capacity_signer, digest, signature)
        if state_uint(receipt, "genesis.usedReceiptNonce") != 0:
            raise PhaseRuntimeError("capacity receipt nonce is already used at the pinned block")
    elif authorization is not None:
        raise PhaseRuntimeError("capacity authorization is only valid for OPEN/COMMIT")

    mode = receipt.get("executionMode")
    tranche = receipt.get("tranche")
    if phase != "DEPLOYMENT":
        receipt_data = _mapping(capacity_receipt.get("receiptData"), "capacity receiptData")
        if (
            _address(receipt_data.get("genesis"), "capacity genesis")
            != _address(runtime_contracts.get("genesisEscrow"), "runtime genesis")
            or state_bytes32(receipt, "genesis.routeHash").lower()
            != str(receipt_data.get("routesHash")).lower()
        ):
            raise PhaseRuntimeError("live Genesis/routeHash differs from the capacity receipt")
    if phase == "OPEN":
        if state_uint(receipt, "genesis.state") != 0:
            raise PhaseRuntimeError("OPEN runtime requires Configured genesis state")
        founder_notional = _uint(
            _mapping(capacity_receipt.get("receiptData"), "capacity receiptData").get(
                "founderNotional"
            ),
            "capacity founderNotional",
        )
        if len(completed) == 1 and state_uint(receipt, "seed.prefundedETH") < founder_notional:
            raise PhaseRuntimeError("resumed OPEN does not prove the completed Founder prefund")
    elif phase == "COMMIT":
        if state_uint(receipt, "genesis.state") != 1:
            raise PhaseRuntimeError("COMMIT runtime requires Open genesis state")
        committed = state_uint(receipt, "genesis.totalCommittedETH")
        projected_basket_budget = committed - committed // 100
        if projected_basket_budget == 0 or projected_basket_budget % 50 != 0:
            raise PhaseRuntimeError(
                "COMMIT totalCommittedETH cannot complete the authorized exact ten-tranche plan"
            )
        # Deposits/withdrawals remain possible after the start checkpoint.  A
        # pinned, valid plan therefore also rechecks the latest total on every
        # preflight so L03 cannot proceed with a newly unexecutable remainder.
        latest = _mapping(rpc("eth_getBlockByNumber", ["latest", False]), "latest block")
        latest_timestamp = _quantity(latest.get("timestamp"), "latest block timestamp")
        receipt_expiry = _uint(
            _mapping(capacity_receipt.get("receiptData"), "capacity receiptData").get(
                "expiresAt"
            ),
            "capacity expiry",
        )
        if latest_timestamp > receipt_expiry:
            raise PhaseRuntimeError("COMMIT latest block is beyond the capacity expiry")
        total_call = _calls_by_label(receipt)["genesis.totalCommittedETH"]
        latest_total = _decode_word(
            rpc(
                "eth_call",
                [
                    {
                        "to": total_call.get("to"),
                        "data": total_call.get("data"),
                        "value": "0x0",
                    },
                    "latest",
                ],
            ),
            "latest totalCommittedETH",
        )
        latest_budget = latest_total - latest_total // 100
        if latest_budget == 0 or latest_budget % 50 != 0:
            raise PhaseRuntimeError(
                "COMMIT latest totalCommittedETH cannot complete the exact ten-tranche plan"
            )
        if len(completed) >= 1 and state_uint(receipt, "genesis.v2StartTimestamp") == 0:
            raise PhaseRuntimeError("COMMIT prefix does not prove the start checkpoint")
        if len(completed) >= 2 and state_uint(receipt, "genesis.v2EndTimestamp") == 0:
            raise PhaseRuntimeError("COMMIT prefix does not prove the end checkpoint")
    elif phase == "SEED" and state_uint(receipt, "genesis.state") != 4:
        raise PhaseRuntimeError("SEED runtime requires LiquidityPending genesis state")
    elif phase == "TRANCHE" and state_uint(receipt, "genesis.state") not in (2, 3):
        raise PhaseRuntimeError("TRANCHE runtime requires Committed or Executing genesis state")
    if phase == "TRANCHE" and mode == "NORMAL":
        detail = _mapping(tranche, "tranche runtime")
        index = int(str(phase_instance).rsplit("_", 1)[-1]) - 1
        nonce = state_uint(receipt, "genesis.trancheNonce")
        executed = state_uint(receipt, "genesis.totalExecutedETH")
        route_hash = state_bytes32(receipt, "genesis.routeHash")
        amount = _uint(detail.get("amount"), "tranche amount")
        min_out = [_uint(value, "tranche minOut") for value in detail.get("minOut", [])]
        if (
            detail.get("index") != index
            or _uint(detail.get("trancheNonce"), "tranche nonce") != nonce
            or _uint(detail.get("totalExecutedETH"), "total executed") != executed
        ):
            raise PhaseRuntimeError("tranche runtime state identity differs")
        commitment = tranche_commitment(
            genesis=str(runtime_contracts.get("genesisEscrow")),
            route_hash=route_hash,
            tranche_nonce=nonce,
            total_executed=executed,
            amount=amount,
            min_out=min_out,
            salt=str(detail.get("salt")),
        )
        if commitment != str(detail.get("commitment")).lower():
            raise PhaseRuntimeError("tranche commitment does not match state/amount/minOut/salt")
        basket_budget = state_uint(receipt, "genesis.basketBudget")
        minimum = state_uint(receipt, "genesis.minExecutableTranche")
        maximum = basket_budget // 10
        maximum -= maximum % 5
        remaining = basket_budget - executed
        expected_executed = maximum * index
        expected_amount = remaining if index == 9 else maximum
        if (
            basket_budget % 50 != 0
            or executed != expected_executed
            or amount != expected_amount
            or amount == 0
            or amount % 5 != 0
            or amount < minimum
            or amount > remaining
            or amount > maximum
        ):
            raise PhaseRuntimeError("tranche amount/index/prior execution state is not the exact ten-step plan")
        leg = amount // 5
        for leg_index, minimum_out in enumerate(min_out):
            reference = state_uint(receipt, "genesis.referenceRateX18.{}".format(leg_index))
            if minimum_out < leg * reference * 97 // 10**20:
                raise PhaseRuntimeError("tranche minOut is below the on-chain reference floor")
        last_success = state_uint(receipt, "genesis.lastSuccessfulTrancheAt")
        first_success = state_uint(receipt, "genesis.firstSuccessfulTrancheAt")
        launch_deadline = state_uint(receipt, "genesis.launchDeadline")
        snapshot_timestamp = int(snapshot.get("timestamp"))
        if snapshot_timestamp >= launch_deadline:
            raise PhaseRuntimeError("tranche snapshot is beyond the launch deadline")
        if last_success and snapshot_timestamp < last_success + 720:
            raise PhaseRuntimeError("tranche snapshot is inside the execution cooldown")
        if index == 9 and first_success and snapshot_timestamp < first_success + 7_200:
            raise PhaseRuntimeError("final tranche snapshot is before the minimum execution span")
        suffix = "{:02d}".format(index + 1)
        commit_row = next((_mapping(item, "tranche commit") for item in transactions if item.get("id") == "T{}C".format(suffix)), None)
        execute_row = next((_mapping(item, "tranche execute") for item in transactions if item.get("id") == "T{}E".format(suffix)), None)
        if (
            commit_row is None
            or execute_row is None
            or commit_row.get("data") != commit_tranche_calldata(commitment)
            or execute_row.get("data") != execute_tranche_calldata(amount, min_out, str(detail.get("salt")))
        ):
            raise PhaseRuntimeError("tranche transaction calldata is not canonical")
        quote = _mapping(detail.get("quoteCall"), "tranche quote call")
        expected_quote_data = genesis_quote_calldata(min_out)
        if (
            quote.get("label") != "zap.executeGenesisBasket"
            or _address(quote.get("to"), "quote target")
            != _address(runtime_contracts.get("zapRouter"), "zapRouter")
            or quote.get("data") != expected_quote_data
            or quote.get("valueWei") != str(amount)
        ):
            raise PhaseRuntimeError("tranche quote call is not exact")
        quote_tx = {
            "from": runtime_contracts.get("genesisEscrow"),
            "to": runtime_contracts.get("zapRouter"),
            "data": expected_quote_data,
            "value": hex(amount),
        }
        actual_quote = rpc("eth_call", [quote_tx, block_tag])
        if actual_quote != quote.get("result"):
            raise PhaseRuntimeError("tranche pinned quote call changed")
        outputs = _hex_bytes(actual_quote, "tranche quote result")
        if len(outputs) != 5 * 32:
            raise PhaseRuntimeError("tranche quote result is not five ABI words")
        if any(int.from_bytes(outputs[i * 32 : (i + 1) * 32], "big") < min_out[i] for i in range(5)):
            raise PhaseRuntimeError("tranche quote is below minOut")
        pending = state_bytes32(receipt, "genesis.pendingTrancheCommitment")
        if len(completed) == 0 and int(pending, 16) != 0:
            raise PhaseRuntimeError("new tranche plan requires no pending commitment")
        if len(completed) == 1:
            pending_block = state_uint(receipt, "genesis.pendingTrancheBlock")
            if pending != commitment or not pending_block + 50 <= block_number < pending_block + 1_200:
                raise PhaseRuntimeError("resumed tranche is outside its committed reveal window")
            latest_block = _mapping(
                rpc("eth_getBlockByNumber", ["latest", False]), "latest tranche block"
            )
            latest_number = _quantity(latest_block.get("number"), "latest tranche block number")
            pending_call = _calls_by_label(receipt)["genesis.pendingTrancheCommitment"]
            latest_pending = rpc(
                "eth_call",
                [
                    {
                        "to": pending_call.get("to"),
                        "data": pending_call.get("data"),
                        "value": "0x0",
                    },
                    "latest",
                ],
            )
            if (
                str(latest_pending).lower() != pending.lower()
                or not pending_block + 50 <= latest_number < pending_block + 1_200
            ):
                raise PhaseRuntimeError("resumed tranche is no longer live at preflight")
    elif phase == "TRANCHE" and mode == "EXPIRE_COMMITMENT":
        if tranche is not None or completed != [] or len(transactions) != 1:
            raise PhaseRuntimeError("commitment-expiry plan shape is invalid")
        pending = state_bytes32(receipt, "genesis.pendingTrancheCommitment")
        pending_block = state_uint(receipt, "genesis.pendingTrancheBlock")
        if int(pending, 16) == 0 or block_number < pending_block + 1_200:
            raise PhaseRuntimeError("pending commitment is not yet expirable")
        row = _mapping(transactions[0], "expiry transaction")
        if not str(row.get("id")).endswith("X") or row.get("data") != "0x" + selector("expireTranche()").hex():
            raise PhaseRuntimeError("commitment-expiry calldata is invalid")
        simulation = rpc(
            "eth_call",
            [
                {
                    "from": row.get("signer"),
                    "to": runtime_contracts.get("genesisEscrow"),
                    "data": row.get("data"),
                    "value": "0x0",
                },
                "latest",
            ],
        )
        if simulation != "0x":
            raise PhaseRuntimeError("commitment-expiry simulation returned unexpected data")
    elif tranche is not None or mode != "NORMAL":
        raise PhaseRuntimeError("tranche-only runtime fields are present in another phase")


def plan_completed_projection(completed: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "id": item["id"],
            "transactionHash": item["transactionHash"],
            "blockNumber": item["blockNumber"],
            "blockHash": item["blockHash"],
        }
        for item in completed
    ]
