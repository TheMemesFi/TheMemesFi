#!/usr/bin/env python3
"""Build the read-only canonical deployment checkpoint.

The builder never signs or broadcasts a transaction. It pins the Task-10
deployment block, independently archives Blockscout's finalized L1-commitment
observation, reconstructs the raw execution header and collects EIP-1186
proofs for every runtime binding published by the public receipt draft.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import sys
import tempfile
from typing import Any, Callable, Mapping, Optional, Sequence
import urllib.request


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from json_schema import load_json
from scanner.metf.deployment_graph import GENESIS_STORAGE_SLOTS, ZAP_STORAGE_SLOTS
from scanner.metf.receipt_trie import ReceiptTrieError, block_header_hash, rlp_encode
from scanner.metf.rpc import HttpJsonTransport, PinnedRpcClient
from validate_public_deployment import (
    EXPLORERS,
    INFRASTRUCTURE_KEYS,
    L1_CHAIN_IDS,
    OUTBOX_ADDRESSES,
    PROJECT_KEYS,
    ROLLUP_ADDRESSES,
    UNDERLYING_KEYS,
    _validate_canonical_checkpoint,
    _validate_derivation,
    _validate_l1_confirmation_receipt,
    _validate_task10_state,
)


MAX_BLOCKSCOUT_BYTES = 1_000_000
Fetcher = Callable[[str], bytes]
Clock = Callable[[], datetime]
RpcTransport = Callable[[bytes], bytes]


class CheckpointBuildError(ValueError):
    pass


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def _strict_object(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise CheckpointBuildError("Blockscout response contains a duplicate JSON key")
        value[key] = item
    return value


def _strict_json(raw: bytes, label: str) -> Mapping[str, Any]:
    if not raw or len(raw) > MAX_BLOCKSCOUT_BYTES:
        raise CheckpointBuildError("{} is empty or oversized".format(label))
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=lambda constant: (_ for _ in ()).throw(
                CheckpointBuildError("{} contains {}".format(label, constant))
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CheckpointBuildError("{} is not strict UTF-8 JSON".format(label)) from exc
    if not isinstance(value, Mapping):
        raise CheckpointBuildError("{} must be an object".format(label))
    return value


def _fetch_blockscout(url: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "mETF-checkpoint-builder/1 (+https://thememeetf.com)",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 200 or response.geturl() != url:
            raise CheckpointBuildError("Blockscout request did not return the exact requested resource")
        raw = response.read(MAX_BLOCKSCOUT_BYTES + 1)
    _strict_json(raw, "Blockscout response")
    return raw


def _rpc_request(
    transport: RpcTransport,
    *,
    request_id: int,
    method: str,
    params: list[Any],
    label: str,
) -> tuple[bytes, Mapping[str, Any]]:
    request = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": params,
    }
    raw = transport(json.dumps(request, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    if not isinstance(raw, bytes):
        raise CheckpointBuildError("{} transport did not return bytes".format(label))
    response = _strict_json(raw, label)
    if set(response) != {"jsonrpc", "id", "result"} or response.get("jsonrpc") != "2.0" or response.get("id") != request_id:
        raise CheckpointBuildError("{} JSON-RPC envelope is malformed".format(label))
    return raw, response


def _hex_bytes(value: Any, label: str, length: int = 0) -> bytes:
    if not isinstance(value, str) or not value.startswith("0x") or len(value[2:]) % 2:
        raise CheckpointBuildError("{} is not canonical hex bytes".format(label))
    try:
        raw = bytes.fromhex(value[2:])
    except ValueError as exc:
        raise CheckpointBuildError("{} is malformed".format(label)) from exc
    if length and len(raw) != length:
        raise CheckpointBuildError("{} must be {} bytes".format(label, length))
    return raw


def _hex_int(value: Any, label: str) -> int:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise CheckpointBuildError("{} is not a canonical hex integer".format(label))
    try:
        number = int(value, 16)
    except ValueError as exc:
        raise CheckpointBuildError("{} is malformed".format(label)) from exc
    if number < 0 or value.lower() != hex(number):
        raise CheckpointBuildError("{} is not a canonical hex integer".format(label))
    return number


def _raw_header(block: Mapping[str, Any]) -> bytes:
    values: list[Any] = [
        _hex_bytes(block.get("parentHash"), "parentHash", 32),
        _hex_bytes(block.get("sha3Uncles"), "sha3Uncles", 32),
        _hex_bytes(block.get("miner"), "miner", 20),
        _hex_bytes(block.get("stateRoot"), "stateRoot", 32),
        _hex_bytes(block.get("transactionsRoot"), "transactionsRoot", 32),
        _hex_bytes(block.get("receiptsRoot"), "receiptsRoot", 32),
        _hex_bytes(block.get("logsBloom"), "logsBloom", 256),
        _hex_int(block.get("difficulty"), "difficulty"),
        _hex_int(block.get("number"), "number"),
        _hex_int(block.get("gasLimit"), "gasLimit"),
        _hex_int(block.get("gasUsed"), "gasUsed"),
        _hex_int(block.get("timestamp"), "timestamp"),
        _hex_bytes(block.get("extraData"), "extraData"),
        _hex_bytes(block.get("mixHash"), "mixHash", 32),
        _hex_bytes(block.get("nonce"), "nonce", 8),
    ]
    optional = (
        ("baseFeePerGas", "int", 0),
        ("withdrawalsRoot", "bytes", 32),
        ("blobGasUsed", "int", 0),
        ("excessBlobGas", "int", 0),
        ("parentBeaconBlockRoot", "bytes", 32),
        ("requestsHash", "bytes", 32),
    )
    missing_seen = False
    for name, kind, length in optional:
        if block.get(name) is None:
            missing_seen = True
            continue
        if missing_seen:
            raise CheckpointBuildError("block header optional fields contain a gap")
        values.append(
            _hex_int(block[name], name) if kind == "int" else _hex_bytes(block[name], name, length)
        )
    return rlp_encode(values)


def _repo_relative(path: Path, root: Path, label: str) -> str:
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise CheckpointBuildError("{} must stay inside the repository".format(label)) from exc
    canonical = PurePosixPath(relative)
    if any(part in ("", ".", "..") for part in canonical.parts):
        raise CheckpointBuildError("{} path is not canonical".format(label))
    return canonical.as_posix()


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.is_symlink() or not path.is_file() or path.read_bytes() != raw:
            raise CheckpointBuildError("refusing to overwrite different evidence: {}".format(path))
        return
    descriptor, temporary_name = tempfile.mkstemp(prefix=".{}-".format(path.name), dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != raw:
                raise CheckpointBuildError("evidence target changed during publication: {}".format(path))
    finally:
        temporary.unlink(missing_ok=True)


def _account(binding: Mapping[str, Any], proof_by_address: Mapping[str, Any]) -> dict[str, Any]:
    address = str(binding["address"])
    proof = proof_by_address.get(address.lower())
    if not isinstance(proof, Mapping):
        raise CheckpointBuildError("missing account proof for {}".format(address))
    return {"address": address, "codehash": binding["codehash"], "proof": dict(proof)}


def build_canonical_checkpoint(
    *,
    deployment_path: Path,
    public_draft_path: Path,
    output_path: Path,
    rpc_url: str,
    l1_rpc_url: str,
    repo_root: Path = ROOT,
    rpc_transport: Optional[RpcTransport] = None,
    l1_rpc_transport: Optional[RpcTransport] = None,
    blockscout_fetcher: Fetcher = _fetch_blockscout,
    clock: Clock = lambda: datetime.now(timezone.utc),
) -> dict[str, Any]:
    root = repo_root.resolve()
    if deployment_path.is_symlink() or public_draft_path.is_symlink():
        raise CheckpointBuildError("checkpoint inputs must not be symlinks")
    deployment_resolved = deployment_path.resolve()
    public_draft_resolved = public_draft_path.resolve()
    _repo_relative(deployment_resolved, root, "Task-10 deployment input")
    _repo_relative(public_draft_resolved, root, "public draft input")
    task10 = load_json(deployment_resolved, "Task-10 deployment receipt")
    public = load_json(public_draft_resolved, "public deployment draft")
    if not isinstance(task10, Mapping) or not isinstance(public, Mapping):
        raise CheckpointBuildError("deployment and public draft must be JSON objects")
    _validate_task10_state(task10)
    _validate_derivation(public, task10)
    chain_id = task10.get("chainId")
    commit = task10.get("gitCommit")
    if chain_id not in EXPLORERS or public.get("explorerBaseUrl") != EXPLORERS[chain_id]:
        raise CheckpointBuildError("unsupported or mismatched explorer")
    if not isinstance(commit, str) or len(commit) != 40:
        raise CheckpointBuildError("deployment commit is malformed")
    expected_prefix = "release/evidence/{}/{}/".format(chain_id, commit)
    output_relative = _repo_relative(output_path, root, "checkpoint output")
    if not output_relative.startswith(expected_prefix):
        raise CheckpointBuildError("checkpoint output must live below {}".format(expected_prefix))
    if not isinstance(rpc_url, str) or not rpc_url.startswith("https://"):
        raise CheckpointBuildError("checkpoint RPC URL must be HTTPS")
    if not isinstance(l1_rpc_url, str) or not l1_rpc_url.startswith("https://"):
        raise CheckpointBuildError("L1 confirmation RPC URL must be HTTPS")

    deployment_raw = deployment_resolved.read_bytes()
    deployment_sha = _sha(deployment_raw)
    deployment_reference = public.get("evidence", {}).get("deploymentReceipt") if isinstance(public.get("evidence"), Mapping) else None
    if not isinstance(deployment_reference, Mapping) or deployment_reference.get("sha256") != deployment_sha:
        raise CheckpointBuildError("public draft does not bind the exact Task-10 receipt")
    block_context = task10.get("blockContext")
    if not isinstance(block_context, Mapping):
        raise CheckpointBuildError("Task-10 block context is missing")
    block_number = block_context.get("number")
    if not isinstance(block_number, int) or isinstance(block_number, bool) or block_number < 1:
        raise CheckpointBuildError("Task-10 block number is malformed")

    transport = rpc_transport or HttpJsonTransport(rpc_url, timeout=20)
    deployment_rpc = PinnedRpcClient(int(chain_id), block_number, transport)
    deployment_rpc.assert_chain_id()
    deployment_block_result = deployment_rpc.get_block(block_number).result
    if not isinstance(deployment_block_result, Mapping):
        raise CheckpointBuildError("deployment RPC block result is malformed")
    try:
        deployment_reconstructed_hash = block_header_hash(deployment_block_result)
    except (ReceiptTrieError, ValueError) as exc:
        raise CheckpointBuildError("deployment RPC block header cannot be reconstructed") from exc
    if (
        deployment_reconstructed_hash.lower() != str(block_context.get("hash") or "").lower()
        or str(deployment_block_result.get("hash") or "").lower() != deployment_reconstructed_hash.lower()
        or _hex_int(deployment_block_result.get("timestamp"), "deployment timestamp")
        != block_context.get("timestamp")
    ):
        raise CheckpointBuildError("RPC block differs from the Task-10 deployment block")

    api_url = "{}/api/v2/blocks/{}".format(public["explorerBaseUrl"], block_number)
    blockscout_raw = blockscout_fetcher(api_url)
    blockscout_response = _strict_json(blockscout_raw, "Blockscout response")
    observed_at = clock()
    if observed_at.tzinfo is None or observed_at.utcoffset() != timezone.utc.utcoffset(observed_at):
        raise CheckpointBuildError("checkpoint clock must return UTC")
    blockscout_sha = _sha(blockscout_raw)
    raw_response_path = output_path.with_name(
        "blockscout-block-{}-{}.json".format(block_number, blockscout_sha)
    )
    response_relative = _repo_relative(raw_response_path, root, "Blockscout response output")
    if not response_relative.startswith(expected_prefix):
        raise CheckpointBuildError("Blockscout response output escaped the evidence directory")

    arbitrum = blockscout_response.get("arbitrum")
    confirmation = arbitrum.get("confirmation_transaction") if isinstance(arbitrum, Mapping) else None
    confirmation_hash = confirmation.get("hash") if isinstance(confirmation, Mapping) else None
    if not isinstance(confirmation_hash, str):
        raise CheckpointBuildError("Blockscout response lacks a confirmation transaction")
    confirmation_hash_raw = _hex_bytes(confirmation_hash, "L1 confirmation transaction", 32)
    if not any(confirmation_hash_raw):
        raise CheckpointBuildError("L1 confirmation transaction is zero")
    expected_l1_chain = L1_CHAIN_IDS[int(chain_id)]
    l1_transport = l1_rpc_transport or HttpJsonTransport(l1_rpc_url, timeout=20)
    _chain_raw, chain_response = _rpc_request(
        l1_transport,
        request_id=1,
        method="eth_chainId",
        params=[],
        label="L1 chain-id response",
    )
    chain_result = chain_response.get("result")
    try:
        observed_l1_chain = int(str(chain_result), 16)
    except (TypeError, ValueError) as exc:
        raise CheckpointBuildError("L1 chain-id response is malformed") from exc
    if observed_l1_chain != expected_l1_chain or chain_result != hex(expected_l1_chain):
        raise CheckpointBuildError("L1 confirmation RPC is connected to the wrong chain")
    l1_receipt_raw, l1_receipt_response = _rpc_request(
        l1_transport,
        request_id=2,
        method="eth_getTransactionReceipt",
        params=[confirmation_hash],
        label="L1 confirmation receipt response",
    )
    l1_receipt_sha = _sha(l1_receipt_raw)
    l1_receipt_path = output_path.with_name(
        "l1-confirmation-{}-{}.json".format(confirmation_hash[2:].lower(), l1_receipt_sha)
    )
    l1_receipt_relative = _repo_relative(l1_receipt_path, root, "L1 confirmation receipt output")
    if not l1_receipt_relative.startswith(expected_prefix):
        raise CheckpointBuildError("L1 confirmation receipt output escaped the evidence directory")

    if not isinstance(arbitrum, Mapping):
        raise CheckpointBuildError("Blockscout response lacks Arbitrum confirmation data")
    confirmed_l2_hash = _validate_l1_confirmation_receipt(
        l1_receipt_response,
        transaction_hash=confirmation_hash,
        send_root=str(arbitrum.get("send_root") or ""),
        rollup_address=ROLLUP_ADDRESSES[int(chain_id)],
        outbox_address=OUTBOX_ADDRESSES[int(chain_id)],
    )
    _confirmed_raw, confirmed_response = _rpc_request(
        transport,
        request_id=100,
        method="eth_getBlockByHash",
        params=[confirmed_l2_hash, False],
        label="L1-confirmed L2 block response",
    )
    block_result = confirmed_response.get("result")
    if not isinstance(block_result, Mapping):
        raise CheckpointBuildError("L1-confirmed L2 block is unavailable")
    confirmed_block_number = _hex_int(block_result.get("number"), "confirmed L2 block number")
    confirmed_timestamp = _hex_int(block_result.get("timestamp"), "confirmed L2 block timestamp")
    try:
        reconstructed_hash = block_header_hash(block_result)
        raw_header = _raw_header(block_result)
    except (ReceiptTrieError, ValueError) as exc:
        raise CheckpointBuildError("L1-confirmed L2 block header cannot be reconstructed") from exc
    if (
        confirmed_block_number < block_number
        or confirmed_timestamp < int(block_context["timestamp"])
        or reconstructed_hash.lower() != confirmed_l2_hash.lower()
        or str(block_result.get("hash") or "").lower() != confirmed_l2_hash.lower()
    ):
        raise CheckpointBuildError("L1-confirmed L2 header does not descend from the deployment height")

    rpc = PinnedRpcClient(int(chain_id), confirmed_block_number, transport)
    rpc.assert_chain_id()
    proof_by_address: dict[str, Any] = {}
    requested: set[str] = set()

    def proof_for(binding: Mapping[str, Any], slots: Sequence[str] = ()) -> None:
        address = str(binding.get("address") or "")
        normalized = address.lower()
        if normalized in requested:
            raise CheckpointBuildError("public draft reuses one runtime address across bindings")
        requested.add(normalized)
        result = rpc.get_proof(address, list(slots)).result
        if not isinstance(result, Mapping):
            raise CheckpointBuildError("RPC account proof is malformed")
        proof_by_address[normalized] = dict(result)

    for key in PROJECT_KEYS:
        slots: Sequence[str] = (
            ZAP_STORAGE_SLOTS
            if key == "zapRouter"
            else GENESIS_STORAGE_SLOTS if key == "genesisEscrow" else ()
        )
        proof_for(public["contracts"][key], slots)
    for token in public["tokens"]:
        proof_for(token)
    for key in INFRASTRUCTURE_KEYS:
        proof_for(public["infrastructure"][key])
    for key in UNDERLYING_KEYS:
        proof_for(public["underlyingInfrastructure"][key])
    for route in public["routes"]:
        proof_for({"address": route["pool"], "codehash": route["poolCodehash"]})

    accounts = {
        "contracts": {key: _account(public["contracts"][key], proof_by_address) for key in PROJECT_KEYS},
        "tokens": [
            {
                "index": index,
                "symbol": token["symbol"],
                "account": _account(token, proof_by_address),
            }
            for index, token in enumerate(public["tokens"])
        ],
        "infrastructure": {
            key: _account(public["infrastructure"][key], proof_by_address) for key in INFRASTRUCTURE_KEYS
        },
        "underlyingInfrastructure": {
            key: _account(public["underlyingInfrastructure"][key], proof_by_address) for key in UNDERLYING_KEYS
        },
        "routePools": [
            {
                "index": index,
                "token": route["token"],
                "account": _account(
                    {"address": route["pool"], "codehash": route["poolCodehash"]}, proof_by_address
                ),
            }
            for index, route in enumerate(public["routes"])
        ],
    }
    checkpoint = {
        "checkpointType": "metf.phase0.canonical-checkpoint",
        "schemaVersion": 1,
        "trustStatus": "blockscout-confirmed-mpt",
        "chainId": chain_id,
        "gitCommit": commit,
        "deploymentReceiptSha256": deployment_sha,
        "explorerBlockUrl": "{}/block/{}".format(public["explorerBaseUrl"], confirmed_block_number),
        "blockscout": {
            "apiUrl": api_url,
            "observedAtUtc": observed_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "response": {"path": response_relative, "sha256": blockscout_sha},
        },
        "l1Confirmation": {
            "chainId": expected_l1_chain,
            "transactionHash": confirmation_hash,
            "receipt": {"path": l1_receipt_relative, "sha256": l1_receipt_sha},
        },
        "rawHeader": "0x" + raw_header.hex(),
        "block": {
            "number": confirmed_block_number,
            "hash": reconstructed_hash,
            "stateRoot": block_result["stateRoot"],
            "timestamp": confirmed_timestamp,
        },
        "accounts": accounts,
    }

    created_raw = not raw_response_path.exists()
    created_l1_receipt = not l1_receipt_path.exists()
    try:
        _atomic_write(raw_response_path, blockscout_raw)
        _atomic_write(l1_receipt_path, l1_receipt_raw)
        _validate_canonical_checkpoint(
            checkpoint,
            public=public,
            task10=task10,
            deployment_sha=deployment_sha,
            root=root,
            reserved_paths={deployment_resolved, public_draft_resolved, output_path.resolve()},
        )
        _atomic_write(output_path, _canonical_bytes(checkpoint))
    except Exception:
        if created_raw:
            raw_response_path.unlink(missing_ok=True)
        if created_l1_receipt:
            l1_receipt_path.unlink(missing_ok=True)
        raise
    return checkpoint


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment", required=True, type=Path)
    parser.add_argument("--public-draft", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--rpc-url-env", default="METF_CHECKPOINT_RPC_URL")
    parser.add_argument("--l1-rpc-url-env", default="METF_L1_RPC_URL")
    args = parser.parse_args(argv)
    rpc_url = os.environ.get(args.rpc_url_env, "")
    l1_rpc_url = os.environ.get(args.l1_rpc_url_env, "")
    try:
        checkpoint = build_canonical_checkpoint(
            deployment_path=args.deployment,
            public_draft_path=args.public_draft,
            output_path=args.output,
            rpc_url=rpc_url,
            l1_rpc_url=l1_rpc_url,
            repo_root=args.repo_root,
        )
    except Exception as exc:
        print("canonical checkpoint build failed: {}".format(exc), file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "PASS",
                "checkpoint": _repo_relative(args.output, args.repo_root.resolve(), "checkpoint output"),
                "sha256": _sha(_canonical_bytes(checkpoint)),
                "block": checkpoint["block"],
                "accounts": 29,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
