#!/usr/bin/env python3
"""Exact local-Anvil execution interface for the Task-10 deployment graph.

This module is deliberately local-only.  It exports raw JSON-RPC evidence for a
rehearsal and keeps the Anvil process alive while callers append lifecycle work;
it never claims canonical remote-chain inclusion.
"""

from __future__ import annotations

import argparse
from contextlib import AbstractContextManager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Mapping, Sequence
import urllib.error
import urllib.request

from deployment_receipt import (
    PUBLIC_RPC_URLS,
    ReceiptError,
    _keccak_bytes,
    _strict_json_bytes,
    transaction_payloads,
    validate_receipt,
    validate_schema_file,
    verify_source_attestation,
)


LOCAL_EXECUTION_ARTIFACT = "metf.phase0.local-anvil-deployment-execution"
LOCAL_TRUST_STATUS = "local-anvil-rehearsal"
DEFAULT_BALANCE_WEI = 10**21
HEX_DATA_RE = re.compile(r"^0x(?:[0-9a-fA-F]{2})*$")
HEX_QUANTITY_RE = re.compile(r"^0x(?:0|[1-9a-f][0-9a-f]*)$")
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _hex_data(value: Any, label: str) -> bytes:
    if not isinstance(value, str) or HEX_DATA_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} is not canonical even-length hex")
    return bytes.fromhex(value[2:])


def _quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or HEX_QUANTITY_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} is not a canonical RPC quantity")
    return int(value, 16)


def _normalize_address(value: Any, label: str) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} is not an address")
    return value.lower()


def _normalize_hash(value: Any, label: str) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} is not a bytes32 hash")
    return value.lower()


def _rlp_length(raw: bytes, offset: int, size: int) -> tuple[int, int]:
    if size <= 0 or offset + size > len(raw):
        raise ReceiptError("raw transaction RLP length-of-length is malformed")
    encoded = raw[offset : offset + size]
    if encoded[0] == 0:
        raise ReceiptError("raw transaction RLP length has a leading zero")
    length = int.from_bytes(encoded, "big")
    if length < 56:
        raise ReceiptError("raw transaction RLP long form is non-canonical")
    return length, offset + size


def _rlp_item(raw: bytes, offset: int) -> tuple[Any, int]:
    if offset >= len(raw):
        raise ReceiptError("raw transaction RLP item is truncated")
    prefix = raw[offset]
    if prefix <= 0x7F:
        return bytes((prefix,)), offset + 1
    if prefix <= 0xB7:
        length = prefix - 0x80
        start = offset + 1
        end = start + length
        if end > len(raw):
            raise ReceiptError("raw transaction RLP string is truncated")
        value = raw[start:end]
        if length == 1 and value and value[0] <= 0x7F:
            raise ReceiptError("raw transaction RLP string is non-canonical")
        return value, end
    if prefix <= 0xBF:
        length, start = _rlp_length(raw, offset + 1, prefix - 0xB7)
        end = start + length
        if end > len(raw):
            raise ReceiptError("raw transaction RLP long string is truncated")
        return raw[start:end], end
    if prefix <= 0xF7:
        length = prefix - 0xC0
        start = offset + 1
    else:
        length, start = _rlp_length(raw, offset + 1, prefix - 0xF7)
    end = start + length
    if end > len(raw):
        raise ReceiptError("raw transaction RLP list is truncated")
    values: List[Any] = []
    cursor = start
    while cursor < end:
        value, cursor = _rlp_item(raw, cursor)
        values.append(value)
    if cursor != end:
        raise ReceiptError("raw transaction RLP list length is inconsistent")
    return values, end


def _decode_type_two_transaction(
    raw_hex: Any, tx_hash: str, *, impersonated: bool = False
) -> Dict[str, Any]:
    raw = _hex_data(raw_hex, "raw transaction")
    if len(raw) < 2 or raw[0] != 2:
        raise ReceiptError("local rehearsal requires a signed EIP-1559 transaction")
    fields, end = _rlp_item(raw, 1)
    if end != len(raw) or not isinstance(fields, list) or len(fields) != 12:
        raise ReceiptError("raw EIP-1559 transaction has an invalid field domain")
    raw_hash = _normalize_hash("0x" + _keccak_bytes(raw).hex(), "raw transaction hash")

    def integer(index: int, label: str) -> int:
        value = fields[index]
        if not isinstance(value, bytes) or (value and value[0] == 0):
            raise ReceiptError(f"raw transaction {label} is not a canonical integer")
        return int.from_bytes(value, "big")

    destination = fields[5]
    data = fields[7]
    access_list = fields[8]
    if not isinstance(destination, bytes) or len(destination) not in (0, 20):
        raise ReceiptError("raw transaction destination is malformed")
    if not isinstance(data, bytes) or not isinstance(access_list, list):
        raise ReceiptError("raw transaction data/access list is malformed")
    decoded = {
        "chainId": integer(0, "chainId"),
        "nonce": integer(1, "nonce"),
        "maxPriorityFeePerGas": integer(2, "maxPriorityFeePerGas"),
        "maxFeePerGas": integer(3, "maxFeePerGas"),
        "gas": integer(4, "gas"),
        "to": None if not destination else "0x" + destination.hex(),
        "value": integer(6, "value"),
        "data": "0x" + data.hex(),
        "accessList": access_list,
        "yParity": integer(9, "yParity"),
        "r": integer(10, "r"),
        "s": integer(11, "s"),
    }
    if impersonated:
        if (
            raw_hash == tx_hash
            or decoded["yParity"] != 0
            or decoded["r"] != 0
            or decoded["s"] != 0
        ):
            raise ReceiptError("raw transaction is not the pinned Anvil impersonation form")
    elif (
        raw_hash != tx_hash
        or decoded["yParity"] not in (0, 1)
        or decoded["r"] == 0
        or decoded["s"] == 0
    ):
        raise ReceiptError("signed raw transaction hash or signature is invalid")
    return decoded


def _read_json_bytes(path: Path, label: str) -> tuple[Dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ReceiptError(f"cannot read {label}: {path}") from exc
    return _strict_json_bytes(raw, label), raw


def _read_json(path: Path, label: str) -> Dict[str, Any]:
    value, _ = _read_json_bytes(path, label)
    return value


def _atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(value, temporary, sort_keys=True, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class JsonRpcClient:
    """Minimal JSON-RPC client with byte-exact request/response recording."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._unrecorded_id = 1_000_000
        self.setup_records: List[Dict[str, Any]] = []
        self.records: List[Dict[str, Any]] = []

    def _call(self, method: str, params: List[Any], request_id: int) -> tuple[Any, str, str]:
        request_value = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }
        request_json = _canonical_json(request_value)
        request = urllib.request.Request(
            self.url,
            data=request_json.encode(),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "mETF-release-verifier/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                response_json = response.read().decode()
        except (OSError, urllib.error.URLError) as exc:
            raise ReceiptError(f"JSON-RPC {method} failed") from exc
        response_value = _strict_json_bytes(
            response_json.encode(), f"JSON-RPC {method} response"
        )
        if not isinstance(response_value, dict) or response_value.get("id") != request_id:
            raise ReceiptError(f"JSON-RPC {method} returned a mismatched response")
        if "error" in response_value:
            raise ReceiptError(f"JSON-RPC {method} error: {response_value['error']}")
        return response_value.get("result"), request_json, response_json

    def call(self, method: str, params: List[Any]) -> Any:
        self._unrecorded_id += 1
        result, _, _ = self._call(method, params, self._unrecorded_id)
        return result

    def record(self, method: str, params: List[Any]) -> Any:
        sequence = len(self.records) + 1
        result, request_json, response_json = self._call(method, params, sequence)
        self.records.append(
            {
                "sequence": sequence,
                "method": method,
                "params": deepcopy(params),
                "requestJson": request_json,
                "requestSha256": _sha256_bytes(request_json.encode()),
                "responseJson": response_json,
                "responseSha256": _sha256_bytes(response_json.encode()),
            }
        )
        return result

    def record_setup(self, method: str, params: List[Any]) -> Any:
        sequence = len(self.setup_records) + 1
        result, request_json, response_json = self._call(method, params, sequence)
        self.setup_records.append(
            {
                "sequence": sequence,
                "method": method,
                "params": deepcopy(params),
                "requestJson": request_json,
                "requestSha256": _sha256_bytes(request_json.encode()),
                "responseJson": response_json,
                "responseSha256": _sha256_bytes(response_json.encode()),
            }
        )
        return result


def validate_local_execution_artifact(
    artifact: Mapping[str, Any],
    *,
    receipt_path: Path,
    build_info_path: Path,
    repo_root: Path,
    manifest_path: Path | None = None,
    schema_path: Path | None = None,
) -> None:
    """Replay Source A and validate every impersonated local transaction and block edge."""

    repo = repo_root.resolve()
    fixed_schema = repo / "deployments" / "anvil-execution.schema.json"
    schema = (schema_path or fixed_schema).resolve()
    manifest = (manifest_path or repo / "deployments" / "bytecode" / "task10-standard.json").resolve()
    receipt_file = receipt_path.resolve()
    build_info_file = build_info_path.resolve()
    if schema != fixed_schema.resolve() or manifest != (
        repo / "deployments" / "bytecode" / "task10-standard.json"
    ).resolve():
        raise ReceiptError("local execution validator requires the repository schemas and manifest")
    for path, label in (
        (receipt_path, "deployment receipt"),
        (build_info_path, "build-info"),
        (manifest_path or manifest, "bytecode manifest"),
        (schema_path or schema, "execution schema"),
    ):
        if path.is_symlink() or not path.is_file():
            raise ReceiptError(f"local execution {label} is missing or symlinked")
    for path, label in ((receipt_file, "receipt"), (build_info_file, "build-info")):
        try:
            path.relative_to(repo)
        except ValueError as exc:
            raise ReceiptError(f"local execution {label} must stay inside repo_root") from exc

    source_receipt, receipt_bytes = _read_json_bytes(receipt_file, "deployment receipt")
    build_info_bytes = build_info_file.read_bytes()
    manifest_bytes = manifest.read_bytes()
    validate_receipt(source_receipt)
    validate_schema_file(source_receipt, repo / "deployments" / "schema.json")
    verify_source_attestation(source_receipt, build_info_file, repo)
    payloads = transaction_payloads(source_receipt, manifest_bytes)
    if len(payloads) != 24:
        raise ReceiptError("Source-A transaction plan is not exactly 24 calls")
    validate_schema_file(artifact, schema)
    transactions = artifact.get("transactions")
    records = artifact.get("rpcRecords")
    setup_records = artifact.get("setupRecords")
    start_nonce = artifact.get("startNonce")
    final_nonce = artifact.get("finalNonce")
    signer = artifact.get("deploymentSigner")
    chain_id = artifact.get("chainId")
    if (
        not isinstance(transactions, list)
        or len(transactions) != 24
        or not isinstance(setup_records, list)
        or len(setup_records) != 2
        or not isinstance(records, list)
        or len(records) != 145
        or not isinstance(start_nonce, int)
        or isinstance(start_nonce, bool)
        or final_nonce != start_nonce + 24
        or not isinstance(signer, str)
        or not isinstance(chain_id, int)
    ):
        raise ReceiptError("local execution nonce or count invariant failed")
    if artifact.get("postDeployment", {}).get("signerNonce") != final_nonce:
        raise ReceiptError("local execution post-deployment nonce differs")
    receipt_chain = source_receipt.get("chainId")
    route_candidate = source_receipt.get("routeCandidate")
    intent = source_receipt.get("deploymentIntent")
    roles = source_receipt.get("roles")
    deployment_factory = source_receipt.get("deploymentFactory")
    if (
        not isinstance(route_candidate, dict)
        or not isinstance(intent, dict)
        or not isinstance(roles, dict)
        or not isinstance(deployment_factory, dict)
    ):
        raise ReceiptError("deployment receipt hand-off domain is incomplete")
    if (
        chain_id != receipt_chain
        or artifact.get("forkOrigin") != PUBLIC_RPC_URLS.get(chain_id)
        or artifact.get("deploymentReceiptSha256") != _sha256_bytes(receipt_bytes)
        or artifact.get("bytecodeManifestSha256") != _sha256_bytes(manifest_bytes)
        or signer != intent.get("signer")
        or start_nonce != intent.get("nonce")
        or artifact.get("forkBlock")
        != {
            "number": route_candidate.get("snapshotBlock"),
            "hash": route_candidate.get("snapshotBlockHash"),
        }
        or artifact.get("lifecycleContinuation")
        != {"status": "live-context-ready", "roles": roles}
    ):
        raise ReceiptError("local execution differs from its Source-A receipt domain")

    def validate_rpc_record(
        record: Any, sequence: int, expected_method: str, label: str
    ) -> Dict[str, Any]:
        if not isinstance(record, dict) or record.get("sequence") != sequence:
            raise ReceiptError(f"{label} RPC sequence is not contiguous")
        if record.get("method") != expected_method or not isinstance(record.get("params"), list):
            raise ReceiptError(f"{label} RPC method mismatch at {sequence}")
        request_json = record.get("requestJson")
        response_json = record.get("responseJson")
        if not isinstance(request_json, str) or not isinstance(response_json, str):
            raise ReceiptError(f"{label} RPC JSON is missing")
        if record.get("requestSha256") != _sha256_bytes(request_json.encode()) or record.get(
            "responseSha256"
        ) != _sha256_bytes(response_json.encode()):
            raise ReceiptError(f"{label} RPC digest mismatch at {sequence}")
        request_value = _strict_json_bytes(
            request_json.encode(), f"{label} RPC request {sequence}"
        )
        response_value = _strict_json_bytes(
            response_json.encode(), f"{label} RPC response {sequence}"
        )
        if request_json != _canonical_json(request_value) or request_value != {
            "jsonrpc": "2.0",
            "id": sequence,
            "method": expected_method,
            "params": record["params"],
        }:
            raise ReceiptError(f"{label} RPC request mismatch at {sequence}")
        if response_value.get("jsonrpc") != "2.0" or response_value.get("id") != sequence:
            raise ReceiptError(f"{label} RPC response mismatch at {sequence}")
        if "error" in response_value or "result" not in response_value:
            raise ReceiptError(f"{label} RPC response failed at {sequence}")
        return response_value

    expected_setup = (
        ("anvil_impersonateAccount", [signer]),
        ("anvil_setBalance", [signer, hex(DEFAULT_BALANCE_WEI)]),
    )
    for sequence, (record, (method, params)) in enumerate(
        zip(setup_records, expected_setup), 1
    ):
        response = validate_rpc_record(record, sequence, method, "local execution setup")
        if record["params"] != params:
            raise ReceiptError(f"local execution setup params mismatch at {sequence}")
        if response.get("result") not in (True, None):
            raise ReceiptError(f"local execution setup failed at {sequence}")

    expected_methods = ["eth_chainId"]
    for _ in transactions:
        expected_methods.extend(
            (
                "eth_estimateGas",
                "eth_sendTransaction",
                "eth_getTransactionReceipt",
                "eth_getRawTransactionByHash",
                "eth_getTransactionByHash",
                "eth_getBlockByHash",
            )
        )
    for sequence, (record, expected_method) in enumerate(zip(records, expected_methods), 1):
        validate_rpc_record(record, sequence, expected_method, "local execution")

    if _strict_json_bytes(
        records[0]["responseJson"].encode(), "local execution chain response"
    ).get("result") != hex(chain_id):
        raise ReceiptError("local execution chain ID response differs")
    tx_hashes: set[str] = set()
    block_hashes: set[str] = set()
    previous_block_hash = _normalize_hash(
        artifact["forkBlock"]["hash"], "local execution fork block hash"
    )
    previous_block_number = int(artifact["forkBlock"]["number"])
    final_receipt: Mapping[str, Any] | None = None
    for index, (row, payload) in enumerate(zip(transactions, payloads)):
        if not isinstance(row, dict) or row.get("sequence") != index + 1:
            raise ReceiptError("local execution transaction sequence differs")
        if (
            row.get("action") != payload["action"]
            or row.get("data") != payload["data"]
            or row.get("to") != payload["to"]
        ):
            raise ReceiptError(f"local execution transaction {index + 1} differs from Source A")
        expected_transaction = {
            "from": signer,
            "data": row.get("data"),
            "value": "0x0",
            "nonce": hex(start_nonce + index),
        }
        if "to" in row:
            expected_transaction["to"] = row["to"]
        if row.get("from") != signer or any(
            row.get(key) != value for key, value in expected_transaction.items()
        ):
            raise ReceiptError(f"local execution transaction {index + 1} differs from its plan")
        contract_creation = index == 0
        if row.get("contractCreation") is not contract_creation or ("to" in row) == contract_creation:
            raise ReceiptError(f"local execution creation domain mismatch at {index + 1}")
        estimate, send, mined, raw_record, tx_record, block_record = records[
            1 + index * 6 : 7 + index * 6
        ]
        if estimate["params"] != [expected_transaction] or send["params"] != [expected_transaction]:
            raise ReceiptError(f"local execution RPC transaction mismatch at {index + 1}")
        tx_hash = _normalize_hash(row.get("txHash"), f"transaction {index + 1} hash")
        if tx_hash in tx_hashes:
            raise ReceiptError("local execution transaction hashes are not unique")
        tx_hashes.add(tx_hash)
        if (
            mined["params"] != [row.get("txHash")]
            or raw_record["params"] != [row.get("txHash")]
            or tx_record["params"] != [row.get("txHash")]
        ):
            raise ReceiptError(f"local execution receipt query mismatch at {index + 1}")
        estimate_value = _strict_json_bytes(
            estimate["responseJson"].encode(), "local execution estimate response"
        ).get("result")
        if estimate_value != row.get("estimatedGas"):
            raise ReceiptError(f"local execution gas estimate mismatch at {index + 1}")
        estimated_gas = _quantity(estimate_value, f"transaction {index + 1} gas estimate")
        if _strict_json_bytes(
            send["responseJson"].encode(), "local execution send response"
        ).get("result") != row.get("txHash"):
            raise ReceiptError(f"local execution transaction hash mismatch at {index + 1}")
        mined_receipt = row.get("receipt")
        if not isinstance(mined_receipt, dict) or _strict_json_bytes(
            mined["responseJson"].encode(), "local execution receipt response"
        ).get("result") != mined_receipt:
            raise ReceiptError(f"local execution mined receipt mismatch at {index + 1}")
        if mined_receipt.get("status") != "0x1" or _normalize_hash(
            mined_receipt.get("transactionHash"), "receipt transaction hash"
        ) != tx_hash:
            raise ReceiptError(f"local execution transaction failed at {index + 1}")
        if str(mined_receipt.get("from") or "").lower() != signer.lower():
            raise ReceiptError(f"local execution receipt signer mismatch at {index + 1}")
        if contract_creation:
            factory_address = _normalize_address(
                deployment_factory.get("address"), "factory"
            )
            if (
                mined_receipt.get("to") is not None
                or _normalize_address(
                    mined_receipt.get("contractAddress"), "factory contract address"
                )
                != factory_address
            ):
                raise ReceiptError("factory creation receipt is not a contract creation")
        elif (
            str(mined_receipt.get("to") or "").lower()
            != str(row.get("to") or "").lower()
            or mined_receipt.get("contractAddress") is not None
        ):
            raise ReceiptError(f"local execution receipt target mismatch at {index + 1}")

        block_hash = _normalize_hash(mined_receipt.get("blockHash"), "receipt block hash")
        block_number = _quantity(mined_receipt.get("blockNumber"), "receipt block number")
        if block_hash in block_hashes or block_number != previous_block_number + 1:
            raise ReceiptError("local execution blocks are duplicated or non-contiguous")
        block_hashes.add(block_hash)
        if _quantity(mined_receipt.get("transactionIndex"), "receipt transaction index") != 0:
            raise ReceiptError("local execution transaction is not alone in its block")
        gas_used = _quantity(mined_receipt.get("gasUsed"), "receipt gas used")
        cumulative_gas = _quantity(
            mined_receipt.get("cumulativeGasUsed"), "receipt cumulative gas"
        )
        if (
            gas_used <= 0
            or gas_used > estimated_gas
            or cumulative_gas != gas_used
            or _quantity(
                mined_receipt.get("effectiveGasPrice"), "receipt effective gas price"
            )
            <= 0
            or mined_receipt.get("type") != "0x2"
        ):
            raise ReceiptError("local execution receipt gas/type semantics are invalid")
        logs = mined_receipt.get("logs")
        if not isinstance(logs, list):
            raise ReceiptError("local execution receipt logs are missing")
        for log in logs:
            if (
                not isinstance(log, dict)
                or _normalize_hash(log.get("transactionHash"), "log transaction hash") != tx_hash
                or _normalize_hash(log.get("blockHash"), "log block hash") != block_hash
                or _quantity(log.get("blockNumber"), "log block number") != block_number
                or _quantity(log.get("transactionIndex"), "log transaction index") != 0
            ):
                raise ReceiptError("local execution log provenance is invalid")

        raw_hex = _strict_json_bytes(
            raw_record["responseJson"].encode(), "raw transaction response"
        ).get("result")
        raw_transaction = _decode_type_two_transaction(raw_hex, tx_hash, impersonated=True)
        if (
            raw_transaction["chainId"] != chain_id
            or raw_transaction["nonce"] != start_nonce + index
            or raw_transaction["to"] != (
                None if contract_creation else str(row["to"]).lower()
            )
            or raw_transaction["value"] != 0
            or raw_transaction["data"] != row["data"].lower()
            or raw_transaction["accessList"] != []
            or raw_transaction["gas"] < gas_used
        ):
            raise ReceiptError(f"raw transaction {index + 1} differs from Source A")

        transaction = _strict_json_bytes(
            tx_record["responseJson"].encode(), "transaction response"
        ).get("result")
        if not isinstance(transaction, dict):
            raise ReceiptError("local execution transaction response is missing")
        queried_to = transaction.get("to")
        queried_to = None if queried_to is None else _normalize_address(queried_to, "queried to")
        if (
            _normalize_hash(transaction.get("hash"), "queried transaction hash") != tx_hash
            or _normalize_address(transaction.get("from"), "queried transaction signer")
            != signer.lower()
            or queried_to != raw_transaction["to"]
            or transaction.get("input") != row["data"].lower()
            or _quantity(transaction.get("value"), "queried transaction value") != 0
            or _quantity(transaction.get("nonce"), "queried transaction nonce")
            != start_nonce + index
            or _quantity(transaction.get("chainId"), "queried transaction chainId") != chain_id
            or _quantity(transaction.get("gas"), "queried transaction gas")
            != raw_transaction["gas"]
            or _quantity(
                transaction.get("maxPriorityFeePerGas"), "queried priority fee"
            )
            != raw_transaction["maxPriorityFeePerGas"]
            or _quantity(transaction.get("maxFeePerGas"), "queried max fee")
            != raw_transaction["maxFeePerGas"]
            or transaction.get("type") != "0x2"
            or _quantity(transaction.get("r"), "queried transaction r") != 0
            or _quantity(transaction.get("s"), "queried transaction s") != 0
            or _quantity(transaction.get("v"), "queried transaction v") != 0
            or _normalize_hash(transaction.get("blockHash"), "queried block hash")
            != block_hash
            or _quantity(transaction.get("blockNumber"), "queried block number")
            != block_number
            or _quantity(transaction.get("transactionIndex"), "queried transaction index") != 0
        ):
            raise ReceiptError(f"queried transaction {index + 1} differs from signed raw bytes")

        if block_record["params"] != [mined_receipt.get("blockHash"), False]:
            raise ReceiptError(f"local execution block query mismatch at {index + 1}")
        block = _strict_json_bytes(
            block_record["responseJson"].encode(), "local execution block response"
        ).get("result")
        if (
            not isinstance(block, dict)
            or _normalize_hash(block.get("hash"), "block hash") != block_hash
            or _normalize_hash(block.get("parentHash"), "block parent hash")
            != previous_block_hash
            or _quantity(block.get("number"), "block number") != block_number
            or block.get("transactions") != [row.get("txHash")]
            or _quantity(block.get("gasUsed"), "block gas used") != gas_used
        ):
            raise ReceiptError("local execution block chain semantics are invalid")
        previous_block_hash = block_hash
        previous_block_number = block_number
        final_receipt = mined_receipt

    post = artifact.get("postDeployment")
    if (
        not isinstance(post, dict)
        or final_receipt is None
        or post.get("blockNumber") != previous_block_number
        or _normalize_hash(post.get("blockHash"), "post-deployment block hash")
        != previous_block_hash
    ):
        raise ReceiptError("local execution post-deployment block differs")
    if (
        receipt_file.read_bytes() != receipt_bytes
        or build_info_file.read_bytes() != build_info_bytes
        or manifest.read_bytes() != manifest_bytes
    ):
        raise ReceiptError("local execution Source-A inputs changed during validation")


class LocalAnvilDeployment(AbstractContextManager["LocalAnvilDeployment"]):
    """Start a pinned fork, execute the exact graph, then yield the live state.

    Callers may use ``rpc``/``rpc_url`` inside the context to append role-bound
    lifecycle transactions.  Exiting the context always terminates Anvil.
    """

    def __init__(
        self,
        receipt_path: Path,
        build_info_path: Path,
        *,
        repo_root: Path,
        output_path: Path | None = None,
        manifest_path: Path | None = None,
        upstream_rpc: str | None = None,
        fork_block: int | None = None,
        port: int = 0,
        anvil_binary: str = "anvil",
    ) -> None:
        self.receipt_path = receipt_path.resolve()
        self.build_info_path = build_info_path.resolve()
        self.repo_root = repo_root.resolve()
        self.output_path = output_path.resolve() if output_path is not None else None
        self.manifest_path = (
            manifest_path.resolve()
            if manifest_path is not None
            else self.repo_root / "deployments" / "bytecode" / "task10-standard.json"
        )
        self.receipt, self._receipt_bytes = _read_json_bytes(
            self.receipt_path, "deployment receipt"
        )
        validate_receipt(self.receipt)
        validate_schema_file(
            self.receipt, self.repo_root / "deployments" / "schema.json"
        )
        verify_source_attestation(self.receipt, self.build_info_path, self.repo_root)
        chain_id = self.receipt.get("chainId")
        if chain_id not in PUBLIC_RPC_URLS:
            raise ReceiptError("local rehearsal receipt has an unsupported chain ID")
        self.chain_id = int(chain_id)
        self.upstream_rpc = upstream_rpc or PUBLIC_RPC_URLS[self.chain_id]
        if self.upstream_rpc != PUBLIC_RPC_URLS[self.chain_id]:
            raise ReceiptError("local rehearsal requires the chain's fixed public fork origin")
        route_candidate = self.receipt.get("routeCandidate")
        if not isinstance(route_candidate, dict):
            raise ReceiptError("local rehearsal receipt has no route candidate")
        snapshot_block = route_candidate.get("snapshotBlock")
        if not isinstance(snapshot_block, int) or snapshot_block <= 0:
            raise ReceiptError("local rehearsal receipt has no valid snapshot block")
        self.fork_block = fork_block if fork_block is not None else snapshot_block
        if self.fork_block != snapshot_block:
            raise ReceiptError("local rehearsal must fork the receipt snapshot block")
        self.port = port or _free_port()
        if not 1 <= self.port <= 65535:
            raise ReceiptError("invalid local Anvil port")
        self.rpc_url = f"http://127.0.0.1:{self.port}"
        self.anvil_binary = anvil_binary
        self.process: subprocess.Popen[str] | None = None
        self.rpc = JsonRpcClient(self.rpc_url)
        self.artifact: Dict[str, Any] | None = None

    def __enter__(self) -> "LocalAnvilDeployment":
        if self.process is not None:
            raise ReceiptError("local rehearsal session is already running")
        self.process = subprocess.Popen(
            [
                self.anvil_binary,
                "--fork-url",
                self.upstream_rpc,
                "--fork-block-number",
                str(self.fork_block),
                "--chain-id",
                str(self.chain_id),
                "--port",
                str(self.port),
                "--silent",
            ],
            cwd=self.repo_root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self._wait_until_ready()
            self._execute_deployment()
        except BaseException:
            self.stop()
            raise
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.stop()

    def stop(self) -> None:
        process = self.process
        self.process = None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        finally:
            if process.stderr is not None:
                process.stderr.close()

    def _wait_until_ready(self) -> None:
        expected_chain_id = hex(self.chain_id)
        for _ in range(240):
            if self.process is not None and self.process.poll() is not None:
                stderr = self.process.stderr.read() if self.process.stderr is not None else ""
                raise ReceiptError(f"Anvil exited before becoming ready: {stderr}")
            try:
                if self.rpc.call("eth_chainId", []) == expected_chain_id:
                    return
            except ReceiptError:
                pass
            time.sleep(0.25)
        raise ReceiptError("Anvil did not become ready")

    def _wait_for_receipt(self, tx_hash: str) -> Mapping[str, Any]:
        for _ in range(400):
            result = self.rpc.call("eth_getTransactionReceipt", [tx_hash])
            if isinstance(result, dict):
                recorded = self.rpc.record("eth_getTransactionReceipt", [tx_hash])
                if not isinstance(recorded, dict):
                    raise ReceiptError("mined transaction receipt disappeared")
                return recorded
            time.sleep(0.025)
        raise ReceiptError(f"transaction was not mined: {tx_hash}")

    def _execute_deployment(self) -> None:
        if self.receipt_path.read_bytes() != self._receipt_bytes:
            raise ReceiptError("deployment receipt changed after Source-A validation")
        chain_id = self.rpc.record("eth_chainId", [])
        if chain_id != hex(self.chain_id):
            raise ReceiptError("local Anvil chain ID differs from the receipt")
        signer = self.receipt["deploymentIntent"]["signer"]
        start_nonce = self.receipt["deploymentIntent"]["nonce"]
        observed_nonce = self.rpc.call("eth_getTransactionCount", [signer, "latest"])
        if int(str(observed_nonce), 16) != start_nonce:
            raise ReceiptError("deployment signer nonce differs at the pinned fork block")
        # Anvil versions return either true or null for this successful admin call.
        self.rpc.record_setup("anvil_impersonateAccount", [signer])
        self.rpc.record_setup("anvil_setBalance", [signer, hex(DEFAULT_BALANCE_WEI)])

        manifest_bytes = self.manifest_path.read_bytes()
        payloads = transaction_payloads(self.receipt, manifest_bytes)
        if len(payloads) != 24:
            raise ReceiptError("local rehearsal requires exactly 24 deployment transactions")
        execution_rows: List[Dict[str, Any]] = []
        for offset, payload in enumerate(payloads):
            sequence = int(payload["sequence"])
            transaction: Dict[str, Any] = {
                "from": signer,
                "data": payload["data"],
                "value": "0x0",
                "nonce": hex(start_nonce + offset),
            }
            if payload["to"] is not None:
                transaction["to"] = payload["to"]
            estimated_gas = self.rpc.record("eth_estimateGas", [transaction])
            tx_hash = self.rpc.record("eth_sendTransaction", [transaction])
            if not isinstance(tx_hash, str) or len(tx_hash) != 66:
                raise ReceiptError(f"transaction {sequence} returned an invalid hash")
            mined = self._wait_for_receipt(tx_hash)
            if mined.get("status") != "0x1" or mined.get("transactionHash") != tx_hash:
                raise ReceiptError(f"transaction {sequence} reverted or mismatched")
            raw_transaction = self.rpc.record("eth_getRawTransactionByHash", [tx_hash])
            transaction_detail = self.rpc.record("eth_getTransactionByHash", [tx_hash])
            block_detail = self.rpc.record(
                "eth_getBlockByHash", [mined.get("blockHash"), False]
            )
            if (
                not isinstance(raw_transaction, str)
                or not isinstance(transaction_detail, dict)
                or not isinstance(block_detail, dict)
            ):
                raise ReceiptError(f"transaction {sequence} has incomplete signed/block evidence")
            row: Dict[str, Any] = {
                "sequence": sequence,
                "action": payload["action"],
                **deepcopy(transaction),
                "contractCreation": payload["to"] is None,
                "estimatedGas": estimated_gas,
                "txHash": tx_hash,
                "receipt": deepcopy(mined),
            }
            execution_rows.append(row)

        final_nonce_hex = self.rpc.call("eth_getTransactionCount", [signer, "latest"])
        final_nonce = int(str(final_nonce_hex), 16)
        if final_nonce != start_nonce + len(payloads):
            raise ReceiptError("deployment signer final nonce does not equal startNonce + 24")
        latest = self.rpc.call("eth_getBlockByNumber", ["latest", False])
        fork = self.rpc.call("eth_getBlockByNumber", [hex(self.fork_block), False])
        if not isinstance(latest, dict) or not isinstance(fork, dict):
            raise ReceiptError("local rehearsal could not export its block context")
        if self.receipt_path.read_bytes() != self._receipt_bytes:
            raise ReceiptError("deployment receipt changed during local execution")
        roles = self.receipt.get("roles")
        if not isinstance(roles, dict):
            raise ReceiptError("deployment receipt roles are missing")
        self.artifact = {
            "artifactType": LOCAL_EXECUTION_ARTIFACT,
            "schemaVersion": 1,
            "trustStatus": LOCAL_TRUST_STATUS,
            "chainId": self.chain_id,
            "forkOrigin": self.upstream_rpc,
            "forkBlock": {
                "number": self.fork_block,
                "hash": fork.get("hash"),
            },
            "rpcUrl": self.rpc_url,
            "deploymentReceiptSha256": _sha256_bytes(self._receipt_bytes),
            "bytecodeManifestSha256": _sha256_bytes(manifest_bytes),
            "deploymentSigner": signer,
            "startNonce": start_nonce,
            "finalNonce": final_nonce,
            "transactions": execution_rows,
            "setupRecords": deepcopy(self.rpc.setup_records),
            "rpcRecords": deepcopy(self.rpc.records),
            "postDeployment": {
                "blockNumber": int(str(latest.get("number")), 16),
                "blockHash": latest.get("hash"),
                "signerNonce": final_nonce,
            },
            "lifecycleContinuation": {
                "status": "live-context-ready",
                "roles": deepcopy(roles),
            },
        }
        validate_local_execution_artifact(
            self.artifact,
            receipt_path=self.receipt_path,
            build_info_path=self.build_info_path,
            repo_root=self.repo_root,
            manifest_path=self.manifest_path,
            schema_path=self.repo_root / "deployments" / "anvil-execution.schema.json",
        )
        self.write_artifact()

    def write_artifact(self) -> None:
        if self.output_path is None or self.artifact is None:
            return
        _atomic_write_json(self.output_path, self.artifact)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--build-info", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--upstream-rpc")
    parser.add_argument("--fork-block", type=int)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        with LocalAnvilDeployment(
            args.receipt,
            args.build_info,
            repo_root=args.repo_root,
            output_path=args.output,
            manifest_path=args.manifest,
            upstream_rpc=args.upstream_rpc,
            fork_block=args.fork_block,
            port=args.port,
        ):
            pass
    except (OSError, ReceiptError) as exc:
        print(f"local deployment rehearsal error: {exc}", file=os.sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
