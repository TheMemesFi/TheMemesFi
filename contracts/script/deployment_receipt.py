#!/usr/bin/env python3
"""Build and validate mETF deployment receipts without trusting authored claims.

The Solidity dry-run captures exact constructor args and deployed runtime bytes. This
tool joins that evidence with solc standard-json build-info, reapplies every declared
library link, permits differences only at compiler-declared immutable references, and
then recomputes creation/init/runtime hashes. No `verified: true` field exists.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Mapping, MutableMapping, Sequence, Tuple
from urllib import error as urllib_error
from urllib.parse import urlparse
from urllib import request as urllib_request


PROJECT_KEYS = (
    "metf",
    "basketVault",
    "zapRouter",
    "feeCollector",
    "feeHook",
    "genesisEscrow",
    "liquiditySeedEscrow",
    "liquidityLock",
)
LIBRARY_KEYS = (
    "genesisSystemValidation",
    "genesisVerification",
    "liquiditySeedValidation",
)
INFRASTRUCTURE_KEYS = (
    "poolManager",
    "positionManager",
    "universalRouter",
    "quoter",
    "permit2",
)
ROUTE_INFRASTRUCTURE_KEYS = ("weth", "v2Router", "v2Factory", "v3Router", "v3Factory")
ATTESTATION_KEYS = ("deploymentFactory",) + LIBRARY_KEYS + PROJECT_KEYS
BYTECODE_CONTRACTS = {
    "deploymentFactory": ("src/deployment/SystemDeploymentFactory.sol", "SystemDeploymentFactory"),
    "genesisSystemValidation": ("src/libraries/GenesisSystemValidation.sol", "GenesisSystemValidation"),
    "genesisVerification": ("src/libraries/GenesisVerification.sol", "GenesisVerification"),
    "liquiditySeedValidation": ("src/libraries/LiquiditySeedValidation.sol", "LiquiditySeedValidation"),
    "metf": ("src/METF.sol", "METF"),
    "basketVault": ("src/BasketVault.sol", "BasketVault"),
    "zapRouter": ("src/ZapRouter.sol", "ZapRouter"),
    "feeCollector": ("src/FeeCollector.sol", "FeeCollector"),
    "feeHook": ("src/FeeHook.sol", "FeeHook"),
    "genesisEscrow": ("src/GenesisEscrow.sol", "GenesisEscrow"),
    "liquiditySeedEscrow": ("src/LiquiditySeedEscrow.sol", "LiquiditySeedEscrow"),
    "liquidityLock": ("src/LiquidityLock.sol", "LiquidityLock"),
}
EXPECTED_DEPLOYMENTS = {
    "genesisSystemValidation": ("CREATE2", "mETF.v1.GenesisSystemValidation", 0, 2),
    "genesisVerification": ("CREATE2", "mETF.v1.GenesisVerification", 0, 2),
    "liquiditySeedValidation": ("CREATE2", "mETF.v1.LiquiditySeedValidation", 0, 2),
    "genesisEscrow": ("CREATE2", "mETF.v1.GenesisEscrow", 0, 2),
    "liquiditySeedEscrow": ("CREATE2", "mETF.v1.LiquiditySeedEscrow", 0, 2),
    "metf": ("CREATE", None, 6, 1),
    "basketVault": ("CREATE", None, 7, 1),
    "feeCollector": ("CREATE", None, 8, 1),
    "zapRouter": ("CREATE", None, 9, 1),
    "feeHook": ("CREATE2", None, 0, 2),
}
FACTORY_DEPLOYMENT_ORDER = tuple(EXPECTED_DEPLOYMENTS)
ATTESTED_ARTIFACT_KEYS = (
    "sourcePath",
    "contractName",
    "constructorArgs",
    "creationCodeKeccak256",
    "initCodeHash",
    "runtimeCodehash",
    "runtimeBytecode",
    "links",
    "deployment",
    "creationLinkReferences",
    "runtimeLinkReferences",
    "librarySelfReferences",
    "immutableReferences",
    "creationCodeLength",
    "runtimeCodeLength",
)
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
HEX_RE = re.compile(r"^0x(?:[0-9a-fA-F]{2})*$")
ZERO_COMMIT = "0" * 40
CANONICAL_SOLC_IDENTITY = "0.8.26+commit.8a97fa7a"
PUBLIC_RPC_URLS = {
    4663: "https://rpc.mainnet.chain.robinhood.com",
    46630: "https://rpc.testnet.chain.robinhood.com",
}
DRY_RUN_STATUS = "dry-run"
LOCAL_REHEARSAL_STATUS = "local-rehearsal"
UNTRUSTED_RPC_STATUS = "untrusted-rpc-archive"
EVIDENCE_STATUSES = {LOCAL_REHEARSAL_STATUS, UNTRUSTED_RPC_STATUS}
SUPPORTED_DEPLOYMENT_STATUSES = {DRY_RUN_STATUS, *EVIDENCE_STATUSES}
LOCAL_ARCHIVE_TRUST = "local-anvil-rehearsal"
UNTRUSTED_ARCHIVE_TRUST = "untrusted-remote-rpc"
PENDING_QUOTE_SERVICE = {
    "status": "pending-task18",
    "endpoint": "",
    "serviceVersion": "",
    "evidenceSha256": "",
}
FINALIZATION_RUNTIME_KEYS = ("deploymentFactory",) + LIBRARY_KEYS + PROJECT_KEYS
HEX_QUANTITY_RE = re.compile(r"^0x(?:0|[1-9a-f][0-9a-f]*)$")
MASK_64 = (1 << 64) - 1
KECCAK_ROUND_CONSTANTS = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
KECCAK_ROTATIONS = (
    (0, 36, 3, 41, 18),
    (1, 44, 10, 45, 2),
    (62, 6, 43, 15, 61),
    (28, 55, 25, 21, 56),
    (27, 20, 39, 8, 14),
)


class ReceiptError(ValueError):
    pass


def _strict_json_bytes(raw: bytes, label: str) -> Dict[str, Any]:
    def reject_duplicates(pairs: Sequence[Tuple[str, Any]]) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ReceiptError(f"{label} contains duplicate key {key!r}")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode(), object_pairs_hook=reject_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptError(f"{label} is not strict JSON") from exc
    if not isinstance(value, dict):
        raise ReceiptError(f"{label} must be an object")
    return value


def _rotl64(value: int, count: int) -> int:
    if count == 0:
        return value & MASK_64
    return ((value << count) | (value >> (64 - count))) & MASK_64


def _keccak_f1600(state: List[int]) -> None:
    for constant in KECCAK_ROUND_CONSTANTS:
        columns = [
            state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20]
            for x in range(5)
        ]
        differences = [
            columns[(x - 1) % 5] ^ _rotl64(columns[(x + 1) % 5], 1) for x in range(5)
        ]
        for y in range(5):
            for x in range(5):
                state[x + 5 * y] ^= differences[x]
        rotated = [0] * 25
        for y in range(5):
            for x in range(5):
                new_x = y
                new_y = (2 * x + 3 * y) % 5
                rotated[new_x + 5 * new_y] = _rotl64(
                    state[x + 5 * y], KECCAK_ROTATIONS[x][y]
                )
        for y in range(5):
            row = rotated[5 * y : 5 * y + 5]
            for x in range(5):
                state[x + 5 * y] = row[x] ^ ((~row[(x + 1) % 5]) & row[(x + 2) % 5])
                state[x + 5 * y] &= MASK_64
        state[0] ^= constant


def _keccak_bytes(data: bytes) -> bytes:
    if not isinstance(data, bytes):
        raise TypeError("keccak input must be bytes")
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    padded.extend(b"\x00" * ((rate - len(padded) % rate) % rate))
    padded[-1] ^= 0x80
    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset : offset + rate]
        for lane in range(rate // 8):
            state[lane] ^= int.from_bytes(block[lane * 8 : lane * 8 + 8], "little")
        _keccak_f1600(state)
    output = b"".join(value.to_bytes(8, "little") for value in state[: rate // 8])
    return output[:32]


def _keccak(data: bytes) -> str:
    return "0x" + _keccak_bytes(data).hex()


def _rlp_create_address(signer: str, nonce: int) -> str:
    raw_signer = bytes.fromhex(_address(signer, "deployment signer")[2:])
    if nonce < 0 or nonce > (1 << 64) - 1:
        raise ReceiptError("deployment nonce exceeds EVM uint64")
    encoded_address = b"\x94" + raw_signer
    if nonce == 0:
        encoded_nonce = b"\x80"
    elif nonce <= 0x7F:
        encoded_nonce = bytes((nonce,))
    else:
        raw_nonce = nonce.to_bytes((nonce.bit_length() + 7) // 8, "big")
        encoded_nonce = bytes((0x80 + len(raw_nonce),)) + raw_nonce
    payload = encoded_address + encoded_nonce
    if len(payload) >= 56:
        raise ReceiptError("unexpected CREATE RLP length")
    return "0x" + _keccak_bytes(bytes((0xC0 + len(payload),)) + payload)[12:].hex()


def _create2_address(deployer: str, salt: str, init_code_hash: str) -> str:
    raw_deployer = bytes.fromhex(_address(deployer, "CREATE2 deployer")[2:])
    raw_salt = bytes.fromhex(_hash(salt, "CREATE2 salt", allow_zero=True)[2:])
    raw_init_hash = bytes.fromhex(_hash(init_code_hash, "CREATE2 initcode hash")[2:])
    return "0x" + _keccak_bytes(b"\xff" + raw_deployer + raw_salt + raw_init_hash)[12:].hex()


def _fold_deployment_digest(
    previous: str,
    kind: int,
    count: int,
    deployed: str,
    salt: str,
    init_code_hash: str,
    create_nonce: int,
) -> str:
    if kind not in (1, 2) or not 0 < count <= (1 << 64) - 1:
        raise ReceiptError("invalid factory deployment digest domain")
    if not 0 <= create_nonce <= (1 << 64) - 1:
        raise ReceiptError("invalid factory CREATE nonce")
    encoded = b"".join(
        (
            bytes.fromhex(_hash(previous, "previous deployment digest", allow_zero=True)[2:]),
            bytes((kind,)),
            count.to_bytes(8, "big"),
            bytes.fromhex(_address(deployed, "factory child")[2:]),
            bytes.fromhex(_hash(salt, "deployment salt", allow_zero=True)[2:]),
            bytes.fromhex(_hash(init_code_hash, "deployment initcode hash")[2:]),
            create_nonce.to_bytes(8, "big"),
        )
    )
    return _keccak(encoded)


@dataclass(frozen=True)
class ExpectedTransaction:
    action: str
    method: str
    artifact: str | None = None
    target: str | None = None
    expected_address: str | None = None
    init_code_hash: str | None = None
    salt: str | None = None
    input_bytes: bytes | None = None


def _selector(signature: str) -> bytes:
    return _keccak_bytes(signature.encode())[:4]


def _word_int(value: int, label: str) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 256:
        raise ReceiptError(f"{label} is outside uint256")
    return value.to_bytes(32, "big")


def _word_address(value: Any, label: str) -> bytes:
    return bytes(12) + bytes.fromhex(_address(value, label)[2:])


def _word_hash(value: Any, label: str, *, allow_zero: bool = False) -> bytes:
    return bytes.fromhex(_hash(value, label, allow_zero=allow_zero)[2:])


def _encode_static_call(signature: str, words: Sequence[bytes]) -> bytes:
    if any(len(word) != 32 for word in words):
        raise ReceiptError(f"invalid ABI word while encoding {signature}")
    return _selector(signature) + b"".join(words)


def _encode_dynamic_bytes_call(signature: str, head_before: Sequence[bytes], payload: bytes) -> bytes:
    if any(len(word) != 32 for word in head_before):
        raise ReceiptError(f"invalid ABI head while encoding {signature}")
    offset = 32 * (len(head_before) + 1)
    padding = bytes((-len(payload)) % 32)
    return (
        _selector(signature)
        + b"".join(head_before)
        + _word_int(offset, f"{signature} bytes offset")
        + _word_int(len(payload), f"{signature} bytes length")
        + payload
        + padding
    )


def _encode_factory_execute(target: str, call_data: bytes) -> bytes:
    # execute(address,bytes): the address precedes the dynamic bytes offset.
    return _encode_dynamic_bytes_call(
        "execute(address,bytes)", [_word_address(target, "factory execute target")], call_data
    )


def _binding(receipt: Mapping[str, Any], section: str, key: str) -> Mapping[str, Any]:
    return _object(_object(receipt.get(section), section).get(key), f"{section}.{key}")


def _derive_graph_hash(receipt: Mapping[str, Any]) -> str:
    """Recompute DeploySystem._verifyAndHash from the closed receipt graph."""

    factory = _object(receipt.get("deploymentFactory"), "deploymentFactory")
    libraries = _object(receipt.get("libraries"), "libraries")
    contracts = _object(receipt.get("contracts"), "contracts")
    seed = _object(receipt.get("seedPolicy"), "seedPolicy")
    genesis = _object(receipt.get("genesisPolicy"), "genesisPolicy")
    canonical = _object(receipt.get("canonicalPoolKey"), "canonicalPoolKey")
    roles = _object(receipt.get("roles"), "roles")
    candidate = _object(receipt.get("routeCandidate"), "routeCandidate")
    candidate_commitment = _keccak(
        b"".join(
            (
                _word_hash(candidate.get("manifestSha256"), "routeCandidate.manifestSha256"),
                _word_int(
                    _integer(candidate.get("snapshotBlock"), "routeCandidate.snapshotBlock", 1),
                    "routeCandidate.snapshotBlock",
                ),
                _word_hash(candidate.get("snapshotBlockHash"), "routeCandidate.snapshotBlockHash"),
            )
        )
    )
    words = [
        _word_int(_integer(receipt.get("chainId"), "chainId"), "chainId"),
        _word_address(factory.get("address"), "deploymentFactory.address"),
    ]
    words.extend(
        _word_address(_object(libraries.get(key), f"libraries.{key}").get("address"), f"libraries.{key}.address")
        for key in LIBRARY_KEYS
    )
    words.extend(
        _word_address(_object(contracts.get(key), f"contracts.{key}").get("address"), f"contracts.{key}.address")
        for key in PROJECT_KEYS
    )
    words.extend(
        (
            _word_hash(receipt.get("routeHash"), "routeHash"),
            _word_hash(receipt.get("seedConfigHash"), "seedConfigHash"),
            _word_int(_integer(seed.get("basketEth"), "seedPolicy.basketEth", 1), "seedPolicy.basketEth"),
            _word_int(
                _integer(seed.get("lpNativeBudget"), "seedPolicy.lpNativeBudget", 1),
                "seedPolicy.lpNativeBudget",
            ),
            _word_int(
                _integer(receipt.get("requiredFounderNotional"), "requiredFounderNotional", 1),
                "requiredFounderNotional",
            ),
            _word_int(
                _integer(genesis.get("minExecutableTranche"), "genesisPolicy.minExecutableTranche", 1),
                "genesisPolicy.minExecutableTranche",
            ),
            _word_int(
                _integer(genesis.get("minRaise"), "genesisPolicy.minRaise", 1),
                "genesisPolicy.minRaise",
            ),
            _word_int(
                _integer(genesis.get("maxRaise"), "genesisPolicy.maxRaise", 1),
                "genesisPolicy.maxRaise",
            ),
            _word_int(
                _integer(genesis.get("perWalletCap"), "genesisPolicy.perWalletCap", 1),
                "genesisPolicy.perWalletCap",
            ),
            _word_hash(receipt.get("systemCommitment"), "systemCommitment"),
            _word_hash(canonical.get("poolId"), "canonicalPoolKey.poolId"),
            _word_hash(receipt.get("hookSalt"), "hookSalt"),
            _word_int(_integer(receipt.get("deploymentCount"), "deploymentCount", 1), "deploymentCount"),
            _word_hash(receipt.get("deploymentDigest"), "deploymentDigest"),
        )
    )
    words.extend(
        _word_address(roles.get(key), f"roles.{key}")
        for key in ("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder")
    )
    words.append(_word_hash(candidate_commitment, "routeCandidate commitment"))
    return _keccak(b"".join(words))


def _require_derived_graph_hash(receipt: Mapping[str, Any]) -> str:
    derived = _derive_graph_hash(receipt)
    if _hash(receipt.get("graphHash"), "graphHash") != derived:
        raise ReceiptError("graphHash differs from independently derived system graph")
    return derived


def _abi_dynamic_bytes(value: bytes, label: str) -> bytes:
    return _word_int(len(value), f"{label} length") + value + bytes((-len(value)) % 32)


def _abi_two_strings_address(first: str, second: str, address: str) -> bytes:
    first_tail = _abi_dynamic_bytes(first.encode(), "first string")
    second_tail = _abi_dynamic_bytes(second.encode(), "second string")
    first_offset = 96
    second_offset = first_offset + len(first_tail)
    return (
        _word_int(first_offset, "first string offset")
        + _word_int(second_offset, "second string offset")
        + _word_address(address, "string tuple address")
        + first_tail
        + second_tail
    )


def _expected_constructor_args(receipt: Mapping[str, Any], key: str) -> bytes:
    """Derive every constructor argument only from the closed receipt graph.

    The caller-provided attestation is deliberately not consulted. This prevents a
    syntactically self-consistent receipt from choosing a different constructor while
    retaining a genuine Source-A manifest hash.
    """

    factory = _address(
        _object(receipt.get("deploymentFactory"), "deploymentFactory").get("address"),
        "deploymentFactory.address",
    )
    intent = _object(receipt.get("deploymentIntent"), "deploymentIntent")
    contracts = _object(receipt.get("contracts"), "contracts")
    roles = _object(receipt.get("roles"), "roles")

    def contract_address(name: str) -> str:
        return _address(_object(contracts.get(name), f"contracts.{name}").get("address"), f"{name} address")

    def contract_hash(name: str) -> str:
        return _hash(_object(contracts.get(name), f"contracts.{name}").get("codehash"), f"{name} codehash")

    def endpoint(section: str, name: str, field: str) -> str:
        return _address(_binding(receipt, section, name).get(field), f"{section}.{name}.{field}")

    def endpoint_hash(section: str, name: str) -> str:
        return _hash(_binding(receipt, section, name).get("codehash"), f"{section}.{name}.codehash")

    if key == "deploymentFactory":
        return _word_address(intent.get("signer"), "deployment signer")
    if key in LIBRARY_KEYS:
        return b""
    if key == "metf":
        return _abi_two_strings_address("Meme ETF", "mETF", contract_address("basketVault"))
    if key == "basketVault":
        tokens = receipt.get("tokens")
        if not isinstance(tokens, list) or len(tokens) != 5:
            raise ReceiptError("BasketVault constructor requires exactly five tokens")
        return b"".join(
            _word_address(_object(token, f"token {index}").get("address"), f"token {index} address")
            for index, token in enumerate(tokens)
        ) + b"".join(
            (
                _word_address(roles.get("guardian"), "guardian"),
                _word_address(factory, "BasketVault setup authority"),
                _word_hash(receipt.get("systemCommitment"), "systemCommitment"),
            )
        )
    if key == "feeCollector":
        return _word_address(roles.get("feeRecipient"), "feeRecipient") + _word_address(
            factory, "FeeCollector setup authority"
        )
    if key == "zapRouter":
        address_words = (
            _word_address(contract_address("basketVault"), "zap vault"),
            _word_address(contract_address("metf"), "zap metf"),
            _word_address(contract_address("feeCollector"), "zap feeCollector"),
            _word_address(endpoint("routeInfrastructure", "weth", "address"), "zap weth"),
            _word_address(endpoint("routeInfrastructure", "v2Router", "address"), "zap v2Router"),
            _word_address(endpoint("routeInfrastructure", "v2Factory", "address"), "zap v2Factory"),
            _word_address(endpoint("routeInfrastructure", "v3Router", "address"), "zap v3Router"),
            _word_address(endpoint("routeInfrastructure", "v3Factory", "address"), "zap v3Factory"),
            _word_address(contract_address("genesisEscrow"), "zap genesis"),
            _word_address(contract_address("liquiditySeedEscrow"), "zap seed"),
            _word_address(factory, "zap setup authority"),
        )
        hash_words = (
            _word_hash(contract_hash("basketVault"), "zap vault codehash"),
            _word_hash(contract_hash("metf"), "zap metf codehash"),
            _word_hash(contract_hash("feeCollector"), "zap feeCollector codehash"),
            _word_hash(endpoint_hash("routeInfrastructure", "weth"), "zap weth codehash"),
            _word_hash(endpoint_hash("routeInfrastructure", "v2Router"), "zap v2Router codehash"),
            _word_hash(endpoint_hash("routeInfrastructure", "v2Factory"), "zap v2Factory codehash"),
            _word_hash(endpoint_hash("routeInfrastructure", "v3Router"), "zap v3Router codehash"),
            _word_hash(endpoint_hash("routeInfrastructure", "v3Factory"), "zap v3Factory codehash"),
            _word_hash(contract_hash("genesisEscrow"), "zap genesis codehash"),
            _word_hash(contract_hash("liquiditySeedEscrow"), "zap seed codehash"),
        )
        return b"".join(address_words + hash_words)
    if key == "feeHook":
        return b"".join(
            (
                _word_address(_binding(receipt, "infrastructure", "poolManager").get("address"), "hook manager"),
                _word_address(contract_address("metf"), "hook metf"),
                _word_address(contract_address("feeCollector"), "hook feeCollector"),
                _word_address(contract_address("liquiditySeedEscrow"), "hook initializer"),
                _word_address(roles.get("guardian"), "hook guardian"),
            )
        )
    if key == "genesisEscrow":
        genesis = _object(receipt.get("genesisPolicy"), "genesisPolicy")
        return b"".join(
            (
                _word_address(factory, "genesis setup authority"),
                _word_address(roles.get("opener"), "genesis opener"),
                _word_address(roles.get("keeper"), "genesis keeper"),
                _word_address(roles.get("capacitySigner"), "genesis capacity signer"),
                _word_address(roles.get("founder"), "genesis founder"),
                _word_int(_integer(genesis.get("minExecutableTranche"), "minExecutableTranche", 1), "min tranche"),
                _word_int(_integer(genesis.get("maxRaise"), "maxRaise", 1), "max raise"),
            )
        )
    if key == "liquiditySeedEscrow":
        return b"".join(
            (
                _word_address(factory, "seed setup authority"),
                _word_address(roles.get("founder"), "seed founder"),
                _word_address(
                    _binding(receipt, "infrastructure", "positionManager").get("address"),
                    "seed position manager",
                ),
            )
        )
    if key == "liquidityLock":
        return _word_address(
            _binding(receipt, "infrastructure", "positionManager").get("address"), "lock position manager"
        ) + _word_address(contract_address("liquiditySeedEscrow"), "lock seed escrow")
    raise ReceiptError(f"unknown constructor domain for {key}")


def _derive_transaction_plan(receipt: Mapping[str, Any]) -> List[ExpectedTransaction]:
    graph_hash = _require_derived_graph_hash(receipt)
    attestation = _object(receipt.get("buildAttestation"), "buildAttestation")
    entries = _object(attestation.get("contracts"), "buildAttestation.contracts")
    _exact(entries, ATTESTATION_KEYS, "buildAttestation.contracts")
    plan: List[ExpectedTransaction] = [
        ExpectedTransaction(
            action="deploy:deploymentFactory",
            method="EOA_CREATE",
            artifact="deploymentFactory",
            expected_address=_address(
                _object(receipt.get("deploymentFactory"), "deploymentFactory").get("address"),
                "deploymentFactory.address",
            ),
            init_code_hash=_hash(
                _object(entries["deploymentFactory"], "factory attestation").get("initCodeHash"),
                "factory initcode hash",
            ),
        )
    ]
    address_sections = {
        **{key: "libraries" for key in LIBRARY_KEYS},
        **{key: "contracts" for key in PROJECT_KEYS},
    }
    for key in FACTORY_DEPLOYMENT_ORDER:
        entry = _object(entries[key], f"attestation {key}")
        deployment = _object(entry.get("deployment"), f"attestation {key}.deployment")
        kind = str(deployment.get("kind") or "")
        plan.append(
            ExpectedTransaction(
                action=f"deploy:{key}",
                method="deployCreate" if kind == "CREATE" else "deployCreate2",
                artifact=key,
                expected_address=_address(
                    _binding(receipt, address_sections[key], key).get("address"), f"{key} address"
                ),
                init_code_hash=_hash(entry.get("initCodeHash"), f"{key} initcode hash"),
                salt=_hash(deployment.get("salt"), f"{key} deployment salt", allow_zero=True),
            )
        )

    contracts = _object(receipt.get("contracts"), "contracts")
    routes = receipt.get("routes")
    if not isinstance(routes, list) or len(routes) != 5:
        raise ReceiptError("transaction plan requires exactly five routes")
    zap = _address(_object(contracts.get("zapRouter"), "contracts.zapRouter").get("address"), "zap")
    for index, route_value in enumerate(routes):
        route = _object(route_value, f"route {index}")
        venue = {"v2": 1, "v3": 2}.get(route.get("venue"))
        if venue is None:
            raise ReceiptError(f"route {index} has invalid venue")
        inner = _encode_static_call(
            "setRoute(uint8,(uint8,address,uint24,bytes32))",
            (
                _word_int(index, "route index"),
                _word_int(venue, "route venue"),
                _word_address(route.get("pool"), "route pool"),
                _word_int(_integer(route.get("fee"), "route fee"), "route fee"),
                _word_hash(route.get("poolCodehash"), "route pool codehash"),
            ),
        )
        plan.append(
            ExpectedTransaction(
                action=f"setup:setRoute:{index}",
                method="execute",
                target=zap,
                input_bytes=_encode_factory_execute(zap, inner),
            )
        )

    def contract_address(key: str) -> str:
        return _address(_object(contracts.get(key), f"contracts.{key}").get("address"), f"{key} address")

    def contract_hash(key: str) -> str:
        return _hash(_object(contracts.get(key), f"contracts.{key}").get("codehash"), f"{key} codehash")

    position_manager = _binding(receipt, "infrastructure", "positionManager")
    seed = contract_address("liquiditySeedEscrow")
    seed_policy = _object(receipt.get("seedPolicy"), "seedPolicy")
    seed_inner = _encode_static_call(
        "commitSeedConfig((address,address,address,address,address,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32),(uint256,uint256))",
        (
            _word_address(contract_address("genesisEscrow"), "seed genesis"),
            _word_address(contract_address("basketVault"), "seed vault"),
            _word_address(contract_address("metf"), "seed metf"),
            _word_address(contract_address("zapRouter"), "seed zap"),
            _word_address(contract_address("feeHook"), "seed hook"),
            _word_hash(contract_hash("genesisEscrow"), "seed genesis codehash"),
            _word_hash(contract_hash("basketVault"), "seed vault codehash"),
            _word_hash(contract_hash("metf"), "seed metf codehash"),
            _word_hash(contract_hash("zapRouter"), "seed zap codehash"),
            _word_hash(contract_hash("feeHook"), "seed hook codehash"),
            _word_hash(receipt.get("routeHash"), "routeHash"),
            _word_int(_integer(seed_policy.get("basketEth"), "seed basketEth", 1), "seed basketEth"),
            _word_int(
                _integer(seed_policy.get("lpNativeBudget"), "seed lpNativeBudget", 1), "seed lpNativeBudget"
            ),
        ),
    )
    plan.append(
        ExpectedTransaction(
            action="setup:commitSeedConfig",
            method="execute",
            target=seed,
            input_bytes=_encode_factory_execute(seed, seed_inner),
        )
    )

    genesis = contract_address("genesisEscrow")
    genesis_inner = _encode_static_call(
        "configureSystem((address,address,address,address,address,address,address,address,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32,bytes32))",
        (
            _word_address(contract_address("basketVault"), "genesis vault"),
            _word_address(contract_address("metf"), "genesis metf"),
            _word_address(contract_address("zapRouter"), "genesis zap"),
            _word_address(contract_address("feeCollector"), "genesis collector"),
            _word_address(contract_address("feeHook"), "genesis hook"),
            _word_address(seed, "genesis seed"),
            _word_address(contract_address("liquidityLock"), "genesis lock"),
            _word_address(position_manager.get("address"), "genesis position manager"),
            _word_hash(contract_hash("basketVault"), "genesis vault codehash"),
            _word_hash(contract_hash("metf"), "genesis metf codehash"),
            _word_hash(contract_hash("zapRouter"), "genesis zap codehash"),
            _word_hash(contract_hash("feeCollector"), "genesis collector codehash"),
            _word_hash(contract_hash("feeHook"), "genesis hook codehash"),
            _word_hash(contract_hash("liquiditySeedEscrow"), "genesis seed codehash"),
            _word_hash(contract_hash("liquidityLock"), "genesis lock codehash"),
            _word_hash(position_manager.get("codehash"), "genesis position manager codehash"),
            _word_hash(receipt.get("routeHash"), "genesis routeHash"),
            _word_hash(receipt.get("seedConfigHash"), "genesis seedConfigHash"),
        ),
    )
    plan.append(
        ExpectedTransaction(
            action="setup:configureGenesis",
            method="execute",
            target=genesis,
            input_bytes=_encode_factory_execute(genesis, genesis_inner),
        )
    )

    static_setups = (
        (
            "setup:configureVault",
            contract_address("basketVault"),
            _encode_static_call(
                "configureSystem(address,address,address)",
                (
                    _word_address(contract_address("metf"), "vault metf"),
                    _word_address(genesis, "vault genesis"),
                    _word_address(contract_address("liquidityLock"), "vault lock"),
                ),
            ),
        ),
        ("setup:configureSeed", seed, _selector("configureSystem()")),
        (
            "setup:configureFeeSources",
            contract_address("feeCollector"),
            _encode_static_call(
                "configureSources(address,address,address)",
                (
                    _word_address(contract_address("zapRouter"), "collector zap"),
                    _word_address(contract_address("feeHook"), "collector hook"),
                    _word_address(genesis, "collector genesis"),
                ),
            ),
        ),
        ("setup:finalizeFeeSources", contract_address("feeCollector"), _selector("finalizeSources()")),
        (
            "setup:finalizeRoutes",
            zap,
            _encode_static_call("finalizeRoutes(bytes32)", (_word_hash(receipt.get("routeHash"), "routeHash"),)),
        ),
    )
    for action, target, inner in static_setups:
        plan.append(
            ExpectedTransaction(
                action=action,
                method="execute",
                target=target,
                input_bytes=_encode_factory_execute(target, inner),
            )
        )
    plan.append(
        ExpectedTransaction(
            action="finalize:sealFactory",
            method="seal",
            input_bytes=_encode_static_call("seal(bytes32)", (_word_hash(graph_hash, "derived graphHash"),)),
        )
    )
    if len(plan) != 24:
        raise ReceiptError("transaction plan must contain exactly 24 transactions")
    return plan


def _artifact_init_code(
    receipt: Mapping[str, Any], manifest: Mapping[str, Any], key: str
) -> bytes:
    manifest_contracts = _object(manifest.get("contracts"), "standard bytecode manifest contracts")
    manifest_entry = _object(manifest_contracts.get(key), f"manifest {key}")
    creation = bytearray(_hex(manifest_entry.get("creationCode"), f"manifest {key} creationCode"))
    attestation_entry = _object(
        _object(_object(receipt.get("buildAttestation"), "buildAttestation").get("contracts"), "attestation contracts").get(key),
        f"attestation {key}",
    )
    references = attestation_entry.get("creationLinkReferences")
    if not isinstance(references, list):
        raise ReceiptError(f"attestation {key} creation links missing")
    for reference_value in references:
        reference = _object(reference_value, f"attestation {key} creation link")
        start = _integer(reference.get("start"), f"{key} link start")
        length = _integer(reference.get("length"), f"{key} link length", 1)
        if length != 20 or start + length > len(creation):
            raise ReceiptError(f"attestation {key} creation link is out of bounds")
        creation[start : start + length] = bytes.fromhex(
            _address(reference.get("address"), f"{key} link address")[2:]
        )
    if _keccak(bytes(creation)) != _hash(
        attestation_entry.get("creationCodeKeccak256"), f"attestation {key} creation hash"
    ):
        raise ReceiptError(f"attestation {key} creation bytes differ from Source A")
    constructor_args = _expected_constructor_args(receipt, key)
    init_code = bytes(creation) + constructor_args
    if _keccak(init_code) != _hash(attestation_entry.get("initCodeHash"), f"attestation {key} initcode hash"):
        raise ReceiptError(f"attestation {key} initcode differs from Source A")
    return init_code


def transaction_payloads(receipt: Mapping[str, Any], manifest_bytes: bytes) -> List[Dict[str, Any]]:
    """Return the independently reconstructed exact 24-call rehearsal payloads."""

    manifest = _strict_json_bytes(manifest_bytes, "standard bytecode manifest")
    factory = _address(
        _object(receipt.get("deploymentFactory"), "deploymentFactory").get("address"), "factory"
    )
    payloads: List[Dict[str, Any]] = []
    for sequence, expected in enumerate(_derive_transaction_plan(receipt), 1):
        if expected.artifact is not None:
            init_code = _artifact_init_code(receipt, manifest, expected.artifact)
            if expected.method == "EOA_CREATE":
                data = init_code
                target = None
            elif expected.method == "deployCreate":
                data = (
                    _selector("deployCreate(bytes,address)")
                    + _word_int(64, "deployCreate offset")
                    + _word_address(expected.expected_address, "deployCreate expected")
                    + _word_int(len(init_code), "deployCreate length")
                    + init_code
                    + bytes((-len(init_code)) % 32)
                )
                target = factory
            else:
                data = (
                    _selector("deployCreate2(bytes,bytes32,address)")
                    + _word_int(96, "deployCreate2 offset")
                    + _word_hash(expected.salt, "deployCreate2 salt", allow_zero=True)
                    + _word_address(expected.expected_address, "deployCreate2 expected")
                    + _word_int(len(init_code), "deployCreate2 length")
                    + init_code
                    + bytes((-len(init_code)) % 32)
                )
                target = factory
        else:
            if expected.input_bytes is None:
                raise ReceiptError(f"transaction {sequence} has no exact calldata")
            data = expected.input_bytes
            target = factory
        payloads.append(
            {
                "sequence": sequence,
                "action": expected.action,
                "to": target,
                "data": "0x" + data.hex(),
            }
        )
    return payloads


def _transaction_rows(
    receipt: Mapping[str, Any], evidence: Mapping[int, Tuple[str, int, str]] | None = None
) -> List[Dict[str, Any]]:
    rows = []
    for sequence, expected in enumerate(_derive_transaction_plan(receipt), 1):
        tx_hash, block_number, block_hash = (
            evidence[sequence]
            if evidence is not None
            else ("0x" + "00" * 32, 0, "0x" + "00" * 32)
        )
        rows.append(
            {
                "sequence": sequence,
                "action": expected.action,
                "method": expected.method,
                "txHash": tx_hash,
                "blockNumber": block_number,
                "blockHash": block_hash,
            }
        )
    return rows


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path, label: str) -> Dict[str, Any]:
    try:
        return _strict_json_bytes(path.read_bytes(), label)
    except OSError as exc:
        raise ReceiptError(f"{label} is not strict JSON: {path}") from exc


def _reject_authored_verification(value: Any, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).lower() in {"verified", "valid", "trusted"} and isinstance(child, bool):
                raise ReceiptError(f"authored trust boolean forbidden at {path}.{key}")
            _reject_authored_verification(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_authored_verification(child, f"{path}[{index}]")


def _object(value: Any, label: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ReceiptError(f"{label} must be an object")
    return value


def _exact(value: Mapping[str, Any], keys: Sequence[str], label: str) -> None:
    if set(value) != set(keys):
        raise ReceiptError(f"{label} must contain exactly {', '.join(keys)}")


def _address(value: Any, label: str) -> str:
    if not isinstance(value, str) or ADDRESS_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} must be an address")
    if int(value, 16) == 0:
        raise ReceiptError(f"{label} must be nonzero")
    return value.lower()


def _hash(value: Any, label: str, *, allow_zero: bool = False) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} must be bytes32")
    if not allow_zero and int(value, 16) == 0:
        raise ReceiptError(f"{label} must be nonzero")
    return value.lower()


def _hex(value: Any, label: str) -> bytes:
    if not isinstance(value, str) or HEX_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} must be even-length hex bytes")
    return bytes.fromhex(value[2:])


def _integer(value: Any, label: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ReceiptError(f"{label} must be an integer >= {minimum}")
    return value


def _decimal_string(value: Any, label: str, minimum: int = 0) -> int:
    if not isinstance(value, str) or re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None:
        raise ReceiptError(f"{label} must be a canonical decimal string")
    parsed = int(value)
    if parsed < minimum:
        raise ReceiptError(f"{label} must be >= {minimum}")
    return parsed


def _is_mainnet_sentinel(value: str) -> bool:
    normalized = _address(value, "mainnet role")
    numeric = int(normalized, 16)
    return numeric <= 0xFFFF or normalized in {
        "0xdec1000000000000000000000000000000004663",
        "0x000000000000000000000000000000000000dead",
        "0x1111111111111111111111111111111111111111",
        "0x2222222222222222222222222222222222222222",
    }


def _schema_type_matches(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return False


def _validate_json_schema(value: Any, schema: Mapping[str, Any], root: Mapping[str, Any], path: str = "$") -> None:
    reference = schema.get("$ref")
    if reference is not None:
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise ReceiptError(f"unsupported schema reference at {path}")
        target: Any = root
        for component in reference[2:].split("/"):
            if not isinstance(target, Mapping) or component not in target:
                raise ReceiptError(f"broken schema reference {reference}")
            target = target[component]
        _validate_json_schema(value, _object(target, f"schema {reference}"), root, path)
        return
    one_of = schema.get("oneOf")
    if one_of is not None:
        if not isinstance(one_of, list) or not one_of:
            raise ReceiptError(f"invalid schema oneOf at {path}")
        matches = 0
        for branch in one_of:
            if not isinstance(branch, Mapping):
                raise ReceiptError(f"invalid schema oneOf branch at {path}")
            try:
                _validate_json_schema(value, branch, root, path)
            except ReceiptError:
                continue
            matches += 1
        if matches != 1:
            raise ReceiptError(f"schema oneOf mismatch at {path}")
    forbidden = schema.get("not")
    if forbidden is not None:
        if not isinstance(forbidden, Mapping):
            raise ReceiptError(f"invalid schema not at {path}")
        try:
            _validate_json_schema(value, forbidden, root, path)
        except ReceiptError:
            pass
        else:
            raise ReceiptError(f"schema forbidden shape at {path}")
    if "const" in schema and value != schema["const"]:
        raise ReceiptError(f"schema const mismatch at {path}")
    if "enum" in schema and value not in schema["enum"]:
        raise ReceiptError(f"schema enum mismatch at {path}")
    expected_type = schema.get("type")
    if expected_type is not None:
        if not isinstance(expected_type, str) or not _schema_type_matches(value, expected_type):
            raise ReceiptError(f"schema type mismatch at {path}: expected {expected_type}")
    if isinstance(value, dict):
        required = schema.get("required", [])
        if not isinstance(required, list):
            raise ReceiptError(f"invalid schema required at {path}")
        missing = [key for key in required if key not in value]
        if missing:
            raise ReceiptError(f"schema missing {', '.join(missing)} at {path}")
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            raise ReceiptError(f"invalid schema properties at {path}")
        if schema.get("additionalProperties") is False:
            extras = set(value) - set(properties)
            if extras:
                raise ReceiptError(f"schema extra keys {sorted(extras)} at {path}")
        for key, child in value.items():
            child_schema = properties.get(key)
            if isinstance(child_schema, Mapping):
                _validate_json_schema(child, child_schema, root, f"{path}.{key}")
    elif isinstance(value, list):
        if len(value) < int(schema.get("minItems", 0)):
            raise ReceiptError(f"schema minItems mismatch at {path}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            raise ReceiptError(f"schema maxItems mismatch at {path}")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, child in enumerate(value):
                _validate_json_schema(child, item_schema, root, f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) < int(schema.get("minLength", 0)):
            raise ReceiptError(f"schema minLength mismatch at {path}")
        pattern = schema.get("pattern")
        if pattern is not None and (not isinstance(pattern, str) or re.search(pattern, value) is None):
            raise ReceiptError(f"schema pattern mismatch at {path}")
    elif isinstance(value, int) and not isinstance(value, bool):
        if "minimum" in schema and value < int(schema["minimum"]):
            raise ReceiptError(f"schema minimum mismatch at {path}")
        if "maximum" in schema and value > int(schema["maximum"]):
            raise ReceiptError(f"schema maximum mismatch at {path}")


def validate_schema_file(receipt: Mapping[str, Any], schema_path: Path) -> None:
    schema = _read_json(schema_path, "deployment receipt schema")
    _validate_json_schema(receipt, schema, schema)


def _contract_output(build_info: Mapping[str, Any], source: str, contract: str) -> Dict[str, Any]:
    try:
        value = build_info["output"]["contracts"][source][contract]
    except (KeyError, TypeError) as exc:
        raise ReceiptError(f"build-info is missing {source}:{contract}") from exc
    return _object(value, f"build output {source}:{contract}")


def _placeholder_bytes(object_hex: str, label: str) -> bytearray:
    if object_hex.startswith("0x"):
        object_hex = object_hex[2:]
    if len(object_hex) % 2:
        raise ReceiptError(f"{label} bytecode has odd length")
    out = bytearray()
    for index in range(0, len(object_hex), 2):
        pair = object_hex[index : index + 2]
        out.append(int(pair, 16) if re.fullmatch(r"[0-9a-fA-F]{2}", pair) else 0)
    return out


def _link_template(
    object_hex: str,
    references: Mapping[str, Any],
    supplied_links: Mapping[str, Any],
    label: str,
) -> Tuple[bytearray, list[Dict[str, Any]]]:
    template = _placeholder_bytes(object_hex, label)
    expected_names = []
    normalized: list[Dict[str, Any]] = []
    for source in sorted(references):
        libraries = _object(references[source], f"{label} link source")
        for library in sorted(libraries):
            fq_name = f"{source}:{library}"
            expected_names.append(fq_name)
            address = _address(supplied_links.get(fq_name), f"{label} link {fq_name}")
            raw_address = bytes.fromhex(address[2:])
            positions = libraries[library]
            if not isinstance(positions, list) or not positions:
                raise ReceiptError(f"{label} link {fq_name} has no positions")
            for position in positions:
                item = _object(position, f"{label} link position")
                start = _integer(item.get("start"), "link start")
                length = _integer(item.get("length"), "link length", 1)
                if length != 20 or start + length > len(template):
                    raise ReceiptError(f"{label} has invalid link reference")
                template[start : start + length] = raw_address
                normalized.append(
                    {"library": fq_name, "start": start, "length": length, "address": address}
                )
    if set(supplied_links) != set(expected_names):
        raise ReceiptError(f"{label} supplied links do not exactly match solc linkReferences")
    normalized.sort(key=lambda item: (item["start"], item["library"]))
    return template, normalized


def _sentinel_link_template(
    object_hex: str, references: Mapping[str, Any], label: str
) -> Tuple[bytearray, Dict[str, str]]:
    template = _placeholder_bytes(object_hex, label)
    sentinels: Dict[str, str] = {}
    for source in sorted(references):
        libraries = _object(references[source], f"{label} link source")
        for library in sorted(libraries):
            fq_name = f"{source}:{library}"
            sentinel = "0x" + _keccak_bytes(fq_name.encode())[-20:].hex()
            sentinels[fq_name] = sentinel
            raw = bytes.fromhex(sentinel[2:])
            for position in libraries[library]:
                item = _object(position, f"{label} link position")
                start = _integer(item.get("start"), "link start")
                length = _integer(item.get("length"), "link length", 1)
                if length != 20 or start + length > len(template):
                    raise ReceiptError(f"{label} has invalid link reference")
                template[start : start + length] = raw
    return template, sentinels


@dataclass(frozen=True)
class RuntimeReconstruction:
    bytecode: bytes
    runtime_links: list[Dict[str, Any]]
    library_self_references: list[Dict[str, Any]]
    immutable_references: list[Dict[str, Any]]


def _immutable_declarations(
    compiled_output: Mapping[str, Any], references: Mapping[str, Any], label: str
) -> Dict[int, str]:
    wanted = {int(value) for value in references}
    declarations: Dict[int, str] = {}

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            ast_id = value.get("id")
            if value.get("nodeType") == "VariableDeclaration" and ast_id in wanted:
                if ast_id in declarations:
                    raise ReceiptError(f"{label} immutable AST id {ast_id} is duplicated")
                if (
                    value.get("stateVariable") is not True
                    or value.get("mutability") != "immutable"
                    or value.get("visibility") != "public"
                    or not isinstance(value.get("name"), str)
                    or not value["name"]
                ):
                    raise ReceiptError(f"{label} immutable AST id {ast_id} is not a public state getter")
                declarations[int(ast_id)] = value["name"]
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    sources = _object(compiled_output.get("sources"), "compiled output sources")
    for source in sources.values():
        visit(_object(source, "compiled source output").get("ast"))
    if set(declarations) != wanted or len(set(declarations.values())) != len(declarations):
        raise ReceiptError(f"{label} immutable references do not map one-to-one to public AST declarations")
    return declarations


def _apply_immutables(
    template: bytearray,
    references: Mapping[str, Any],
    expected_values: Mapping[str, bytes],
    compiled_output: Mapping[str, Any],
    label: str,
) -> list[Dict[str, Any]]:
    declarations = _immutable_declarations(compiled_output, references, label)
    if set(expected_values) != set(declarations.values()):
        raise ReceiptError(f"{label} expected immutable domain is incomplete")
    occupied: set[int] = set()
    normalized: list[Dict[str, Any]] = []
    for ast_id in sorted(references, key=lambda value: int(value)):
        name = declarations[int(ast_id)]
        expected = expected_values[name]
        if not isinstance(expected, bytes) or len(expected) != 32:
            raise ReceiptError(f"{label} immutable {name} must be one ABI word")
        positions = references[ast_id]
        if not isinstance(positions, list) or not positions:
            raise ReceiptError(f"{label} immutable {ast_id} has no positions")
        for position in positions:
            item = _object(position, f"{label} immutable position")
            start = _integer(item.get("start"), "immutable start")
            length = _integer(item.get("length"), "immutable length", 1)
            if (
                length != len(expected)
                or start + length > len(template)
                or any(offset in occupied for offset in range(start, start + length))
            ):
                raise ReceiptError(f"{label} immutable references overlap or exceed runtime")
            template[start : start + length] = expected
            occupied.update(range(start, start + length))
            normalized.append(
                {
                    "astId": int(ast_id),
                    "start": start,
                    "length": length,
                    "value": "0x" + expected.hex(),
                }
            )
    normalized.sort(key=lambda item: (item["start"], item["astId"]))
    return normalized


def _expected_library_links(receipt: Mapping[str, Any], label: str) -> Dict[str, str]:
    expected: Dict[str, str] = {}
    if label == "genesisEscrow":
        expected = {
            "src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation": _address(
                _binding(receipt, "libraries", "genesisSystemValidation").get("address"),
                "GenesisSystemValidation address",
            ),
            "src/libraries/GenesisVerification.sol:GenesisVerification": _address(
                _binding(receipt, "libraries", "genesisVerification").get("address"),
                "GenesisVerification address",
            ),
        }
    elif label == "liquiditySeedEscrow":
        expected = {
            "src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation": _address(
                _binding(receipt, "libraries", "liquiditySeedValidation").get("address"),
                "LiquiditySeedValidation address",
            )
        }
    return expected


def _reconstruct_runtime(
    output: Mapping[str, Any],
    compiled_output: Mapping[str, Any],
    label: str,
    deployed_address: str,
    links: Mapping[str, str],
    expected_immutables: Mapping[str, bytes],
) -> RuntimeReconstruction:
    evm = _object(output.get("evm"), f"{label}.evm")
    runtime = _object(evm.get("deployedBytecode"), f"{label}.deployedBytecode")
    linked_runtime, runtime_links = _link_template(
        str(runtime.get("object") or ""),
        _object(runtime.get("linkReferences") or {}, f"{label}.runtime linkReferences"),
        links,
        f"{label} runtime",
    )
    library_self_references: list[Dict[str, Any]] = []
    if label in LIBRARY_KEYS:
        raw_address = bytes.fromhex(_address(deployed_address, f"{label} deployed address")[2:])
        if (
            len(linked_runtime) < 23
            or linked_runtime[0] != 0x73
            or any(linked_runtime[1:21])
            or linked_runtime[21:23] != b"\x30\x14"
        ):
            raise ReceiptError(f"{label} compiler library self-reference mismatch")
        linked_runtime[1:21] = raw_address
        library_self_references.append(
            {"start": 1, "length": 20, "address": deployed_address.lower()}
        )
    immutable_references = _apply_immutables(
        linked_runtime,
        _object(runtime.get("immutableReferences") or {}, f"{label}.immutableReferences"),
        expected_immutables,
        compiled_output,
        label,
    )
    return RuntimeReconstruction(
        bytecode=bytes(linked_runtime),
        runtime_links=runtime_links,
        library_self_references=library_self_references,
        immutable_references=immutable_references,
    )


def _canonical_pool_id(receipt: Mapping[str, Any]) -> str:
    contracts = _object(receipt.get("contracts"), "contracts")
    metf = _address(_object(contracts.get("metf"), "contracts.metf").get("address"), "METF address")
    hook = _address(
        _object(contracts.get("feeHook"), "contracts.feeHook").get("address"), "FeeHook address"
    )
    return _keccak(
        bytes(32)
        + _word_address(metf, "canonical METF")
        + _word_int(3_000, "canonical LP fee")
        + _word_int(60, "canonical tick spacing")
        + _word_address(hook, "canonical FeeHook")
    )


def _derived_system_commitment(
    receipt: Mapping[str, Any], runtime_hashes: Mapping[str, str]
) -> str:
    contracts = _object(receipt.get("contracts"), "contracts")

    def contract_address(key: str) -> str:
        return _address(
            _object(contracts.get(key), f"contracts.{key}").get("address"), f"{key} address"
        )

    position_manager = _binding(receipt, "infrastructure", "positionManager")
    typehash = _keccak(
        b"SystemCommitment(uint256 chainId,address vault,address metf,bytes32 metfCodehash,address genesisEscrow,bytes32 genesisEscrowCodehash,address liquidityLock,bytes32 liquidityLockCodehash,address positionManager,bytes32 positionManagerCodehash,address liquiditySeedEscrow,bytes32 liquiditySeedEscrowCodehash)"
    )
    return _keccak(
        b"".join(
            (
                _word_hash(typehash, "system commitment typehash"),
                _word_int(_integer(receipt.get("chainId"), "chainId", 1), "chainId"),
                _word_address(contract_address("basketVault"), "commitment vault"),
                _word_address(contract_address("metf"), "commitment METF"),
                _word_hash(runtime_hashes["metf"], "fresh METF codehash"),
                _word_address(contract_address("genesisEscrow"), "commitment genesis"),
                _word_hash(runtime_hashes["genesisEscrow"], "fresh Genesis codehash"),
                _word_address(contract_address("liquidityLock"), "commitment lock"),
                _word_hash(runtime_hashes["liquidityLock"], "fresh LiquidityLock codehash"),
                _word_address(position_manager.get("address"), "commitment position manager"),
                _word_hash(position_manager.get("codehash"), "position manager codehash"),
                _word_address(contract_address("liquiditySeedEscrow"), "commitment seed"),
                _word_hash(
                    runtime_hashes["liquiditySeedEscrow"], "fresh LiquiditySeedEscrow codehash"
                ),
            )
        )
    )


def _derive_expected_runtime_graph(
    receipt: Mapping[str, Any], compiled_output: Mapping[str, Any]
) -> Tuple[Dict[str, RuntimeReconstruction], Dict[str, Dict[str, str]]]:
    contracts = _object(receipt.get("contracts"), "contracts")
    roles = _object(receipt.get("roles"), "roles")
    runtime_graph: Dict[str, RuntimeReconstruction] = {}
    runtime_hashes: Dict[str, str] = {}
    expected_links: Dict[str, Dict[str, str]] = {}

    def deployed_address(key: str) -> str:
        if key == "deploymentFactory":
            value = _object(receipt.get("deploymentFactory"), "deploymentFactory").get("address")
        elif key in LIBRARY_KEYS:
            value = _binding(receipt, "libraries", key).get("address")
        else:
            value = _binding(receipt, "contracts", key).get("address")
        return _address(value, f"{key} deployed address")

    def contract_address(key: str) -> str:
        return deployed_address(key)

    def endpoint(section: str, key: str) -> Mapping[str, Any]:
        return _binding(receipt, section, key)

    def address_value(value: Any, label: str) -> bytes:
        return _word_address(value, label)

    def hash_value(value: Any, label: str) -> bytes:
        return _word_hash(value, label)

    def add(key: str, values: Mapping[str, bytes]) -> None:
        source, contract = BYTECODE_CONTRACTS[key]
        links = _expected_library_links(receipt, key)
        reconstruction = _reconstruct_runtime(
            _contract_output({"output": compiled_output}, source, contract),
            compiled_output,
            key,
            deployed_address(key),
            links,
            values,
        )
        runtime_graph[key] = reconstruction
        runtime_hashes[key] = _keccak(reconstruction.bytecode)
        expected_links[key] = links

    add("deploymentFactory", {})
    for key in LIBRARY_KEYS:
        add(key, {})

    genesis_policy = _object(receipt.get("genesisPolicy"), "genesisPolicy")
    minimum_input = _integer(
        genesis_policy.get("minExecutableTranche"), "genesisPolicy.minExecutableTranche", 1
    )
    minimum_tranche = ((minimum_input + 4) // 5) * 5
    maximum_raise = _integer(genesis_policy.get("maxRaise"), "genesisPolicy.maxRaise", 1)
    required_raise = ((minimum_tranche * 1_000 + 98) // 99 + 499) // 500 * 500
    minimum_raise = max(10**18, required_raise)
    per_wallet_cap = min(5 * 10**17, maximum_raise // 10) // 500 * 500
    if (
        genesis_policy.get("minRaise") != minimum_raise
        or genesis_policy.get("perWalletCap") != per_wallet_cap
    ):
        raise ReceiptError("genesis immutable policy differs from the constructor derivation")
    add(
        "genesisEscrow",
        {
            "opener": address_value(roles.get("opener"), "genesis opener"),
            "keeper": address_value(roles.get("keeper"), "genesis keeper"),
            "capacitySigner": address_value(roles.get("capacitySigner"), "capacity signer"),
            "founder": address_value(roles.get("founder"), "genesis founder"),
            "minExecutableTranche": _word_int(minimum_tranche, "minimum tranche"),
            "minRaise": _word_int(minimum_raise, "minimum raise"),
            "maxRaise": _word_int(maximum_raise, "maximum raise"),
            "perWalletCap": _word_int(per_wallet_cap, "per-wallet cap"),
        },
    )

    position_manager = endpoint("infrastructure", "positionManager")
    pool_manager = endpoint("infrastructure", "poolManager")
    permit2 = endpoint("infrastructure", "permit2")
    add(
        "liquidityLock",
        {
            "positionManager": address_value(position_manager.get("address"), "lock position manager"),
            "seedEscrow": address_value(
                contract_address("liquiditySeedEscrow"), "lock seed escrow"
            ),
        },
    )
    add(
        "liquiditySeedEscrow",
        {
            "founder": address_value(roles.get("founder"), "seed founder"),
            "positionManager": address_value(
                position_manager.get("address"), "seed position manager"
            ),
            "poolManager": address_value(pool_manager.get("address"), "seed pool manager"),
            "permit2": address_value(permit2.get("address"), "seed permit2"),
            "lock": address_value(contract_address("liquidityLock"), "seed lock"),
            "positionManagerCodehash": hash_value(
                position_manager.get("codehash"), "position manager codehash"
            ),
            "poolManagerCodehash": hash_value(
                pool_manager.get("codehash"), "pool manager codehash"
            ),
            "permit2Codehash": hash_value(permit2.get("codehash"), "permit2 codehash"),
            "liquidityLockCodehash": hash_value(
                runtime_hashes["liquidityLock"], "fresh LiquidityLock codehash"
            ),
        },
    )
    add(
        "metf",
        {"vault": address_value(contract_address("basketVault"), "METF vault")},
    )

    system_commitment = _derived_system_commitment(receipt, runtime_hashes)
    if _hash(receipt.get("systemCommitment"), "systemCommitment") != system_commitment:
        raise ReceiptError("systemCommitment differs from freshly reconstructed runtime codehashes")
    add("basketVault", {"systemCommitment": hash_value(system_commitment, "system commitment")})
    add(
        "feeCollector",
        {"recipient": address_value(roles.get("feeRecipient"), "fee recipient")},
    )

    route_infrastructure = _object(receipt.get("routeInfrastructure"), "routeInfrastructure")
    add(
        "zapRouter",
        {
            "vault": address_value(contract_address("basketVault"), "zap vault"),
            "metf": address_value(contract_address("metf"), "zap METF"),
            "feeCollector": address_value(contract_address("feeCollector"), "zap collector"),
            "weth": address_value(
                _object(route_infrastructure.get("weth"), "weth").get("address"), "zap WETH"
            ),
            "v2Router": address_value(
                _object(route_infrastructure.get("v2Router"), "v2Router").get("address"),
                "zap v2 router",
            ),
            "v2Factory": address_value(
                _object(route_infrastructure.get("v2Factory"), "v2Factory").get("address"),
                "zap v2 factory",
            ),
            "v3Router": address_value(
                _object(route_infrastructure.get("v3Router"), "v3Router").get("address"),
                "zap v3 router",
            ),
            "v3Factory": address_value(
                _object(route_infrastructure.get("v3Factory"), "v3Factory").get("address"),
                "zap v3 factory",
            ),
            "genesisEscrow": address_value(
                contract_address("genesisEscrow"), "zap genesis"
            ),
            "liquiditySeedEscrow": address_value(
                contract_address("liquiditySeedEscrow"), "zap seed"
            ),
            "vaultCodehash": hash_value(runtime_hashes["basketVault"], "fresh vault codehash"),
            "metfCodehash": hash_value(runtime_hashes["metf"], "fresh METF codehash"),
            "feeCollectorCodehash": hash_value(
                runtime_hashes["feeCollector"], "fresh collector codehash"
            ),
            "wethCodehash": hash_value(
                _object(route_infrastructure.get("weth"), "weth").get("codehash"),
                "WETH codehash",
            ),
            "v2RouterCodehash": hash_value(
                _object(route_infrastructure.get("v2Router"), "v2Router").get("codehash"),
                "v2 router codehash",
            ),
            "v2FactoryCodehash": hash_value(
                _object(route_infrastructure.get("v2Factory"), "v2Factory").get("codehash"),
                "v2 factory codehash",
            ),
            "v3RouterCodehash": hash_value(
                _object(route_infrastructure.get("v3Router"), "v3Router").get("codehash"),
                "v3 router codehash",
            ),
            "v3FactoryCodehash": hash_value(
                _object(route_infrastructure.get("v3Factory"), "v3Factory").get("codehash"),
                "v3 factory codehash",
            ),
            "genesisEscrowCodehash": hash_value(
                runtime_hashes["genesisEscrow"], "fresh genesis codehash"
            ),
            "liquiditySeedEscrowCodehash": hash_value(
                runtime_hashes["liquiditySeedEscrow"], "fresh seed codehash"
            ),
        },
    )

    canonical_pool_id = _canonical_pool_id(receipt)
    canonical = _object(receipt.get("canonicalPoolKey"), "canonicalPoolKey")
    if _hash(canonical.get("poolId"), "canonical pool ID") != canonical_pool_id:
        raise ReceiptError("canonicalPoolId differs from the independently encoded PoolKey")
    add(
        "feeHook",
        {
            "poolManager": address_value(pool_manager.get("address"), "hook pool manager"),
            "metfCurrency": address_value(contract_address("metf"), "hook METF currency"),
            "feeCollector": address_value(contract_address("feeCollector"), "hook collector"),
            "initializer": address_value(
                contract_address("liquiditySeedEscrow"), "hook initializer"
            ),
            "canonicalPoolId": hash_value(canonical_pool_id, "canonical pool ID"),
        },
    )

    if set(runtime_graph) != set(ATTESTATION_KEYS):
        raise ReceiptError("fresh runtime graph is incomplete")
    for key, codehash in runtime_hashes.items():
        if _hash(_runtime_binding(receipt, key).get("codehash"), f"{key} binding codehash") != codehash:
            raise ReceiptError(f"{key} binding codehash differs from Source-A immutable reconstruction")
    return runtime_graph, expected_links


def _attest_contract(
    entry: MutableMapping[str, Any],
    output: Mapping[str, Any],
    label: str,
    expected_links: Mapping[str, str],
    expected_runtime: RuntimeReconstruction,
) -> None:
    evm = _object(output.get("evm"), f"{label}.evm")
    creation = _object(evm.get("bytecode"), f"{label}.bytecode")
    supplied_links = _object(entry.get("links"), f"{label}.links")
    normalized_supplied_links = {
        name: _address(address, f"{label} link {name}") for name, address in supplied_links.items()
    }
    if normalized_supplied_links != dict(expected_links):
        raise ReceiptError(f"{label} authored library links differ from the closed graph")
    linked_creation, creation_links = _link_template(
        str(creation.get("object") or ""),
        _object(creation.get("linkReferences") or {}, f"{label}.creation linkReferences"),
        expected_links,
        f"{label} creation",
    )
    constructor_args = _hex(entry.get("constructorArgs"), f"{label}.constructorArgs")
    if _keccak(bytes(linked_creation)) != _hash(entry.get("creationCodeKeccak256"), f"{label}.creationCodeKeccak256"):
        raise ReceiptError(f"{label} linked creation code hash mismatch")
    if _keccak(bytes(linked_creation) + constructor_args) != _hash(entry.get("initCodeHash"), f"{label}.initCodeHash"):
        raise ReceiptError(f"{label} initcode hash mismatch")

    actual_runtime = _hex(entry.get("runtimeBytecode"), f"{label}.runtimeBytecode")
    if expected_runtime.bytecode != actual_runtime:
        raise ReceiptError(f"{label} runtime differs from independently derived immutable values")
    runtime_hash = _keccak(actual_runtime)
    if runtime_hash != _hash(entry.get("runtimeCodehash"), f"{label}.runtimeCodehash"):
        raise ReceiptError(f"{label} runtime codehash mismatch")
    entry["creationLinkReferences"] = creation_links
    entry["runtimeLinkReferences"] = expected_runtime.runtime_links
    entry["librarySelfReferences"] = expected_runtime.library_self_references
    entry["immutableReferences"] = expected_runtime.immutable_references
    entry["creationCodeLength"] = len(linked_creation)
    entry["runtimeCodeLength"] = len(actual_runtime)


def _git(repo: Path, args: Sequence[str], *, check: bool = True) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
    )
    if check and completed.returncode != 0:
        raise ReceiptError(completed.stderr.decode(errors="replace").strip() or "git command failed")
    return completed.stdout.decode().strip()


def _git_raw(repo: Path, args: Sequence[str], label: str) -> bytes:
    completed = subprocess.run(
        ["git", *args], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
    )
    if completed.returncode != 0:
        raise ReceiptError(
            completed.stderr.decode(errors="replace").strip() or f"git failed while reading {label}"
        )
    return completed.stdout


def _solc_executable() -> str:
    candidates = [
        shutil.which("solc"),
        str(Path.home() / ".svm" / "0.8.26" / "solc-0.8.26"),
        str(Path.home() / "Library" / "Application Support" / "svm" / "0.8.26" / "solc-0.8.26"),
    ]
    executable = next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)
    if executable is None:
        raise ReceiptError("solc is not on PATH; exact compiler attestation unavailable")
    return executable


def _normalize_solc_identity(version_output: str) -> str:
    match = re.search(r"(?:Version:\s*)?(0\.8\.26\+commit\.8a97fa7a)(?:\.[^\s]+)?", version_output)
    if match is None or match.group(1) != CANONICAL_SOLC_IDENTITY:
        raise ReceiptError("unexpected solc identity")
    return match.group(1)


def _solc_identity() -> str:
    executable = _solc_executable()
    completed = subprocess.run(
        [executable, "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
    )
    if completed.returncode != 0:
        raise ReceiptError("solc --version failed")
    return _normalize_solc_identity(completed.stdout.decode(errors="replace"))


def _compiler_output_digest(compiled_output: Mapping[str, Any]) -> str:
    contracts = _object(compiled_output.get("contracts"), "solc output contracts")
    canonical = json.dumps({"contracts": contracts}, sort_keys=True, separators=(",", ":")).encode()
    return _sha(canonical)


def _parse_dependency_lock(lock_bytes: bytes, repo: Path) -> Dict[str, Dict[str, Any]]:
    lock = _strict_json_bytes(lock_bytes, "dependency lock")
    _exact(lock, ("version", "dependencies"), "dependency lock")
    if lock.get("version") != 1 or not isinstance(lock.get("dependencies"), list):
        raise ReceiptError("unsupported dependency lock")
    dependencies: Dict[str, Dict[str, Any]] = {}
    repo_root = repo.resolve()
    for index, raw_entry in enumerate(lock["dependencies"]):
        entry = _object(raw_entry, f"dependency lock entry {index}")
        _exact(entry, ("name", "repository", "commit", "localPath"), f"dependency lock entry {index}")
        name = entry.get("name")
        commit = entry.get("commit")
        repository = entry.get("repository")
        local_path = entry.get("localPath")
        if (
            not isinstance(name, str)
            or re.fullmatch(r"[a-z0-9-]+", name) is None
            or name in dependencies
            or not isinstance(commit, str)
            or COMMIT_RE.fullmatch(commit) is None
            or not isinstance(repository, str)
            or not repository.startswith("https://")
            or local_path != f"contracts/lib/{name}"
        ):
            raise ReceiptError("dependency lock entry is not canonical")
        dependency_root = (repo / local_path).resolve()
        try:
            dependency_root.relative_to(repo_root)
        except ValueError as exc:
            raise ReceiptError("dependency path escapes repository") from exc
        if _git(dependency_root, ["rev-parse", "HEAD"]) != commit:
            raise ReceiptError(f"dependency {name} HEAD differs from lock")
        if _git(dependency_root, ["status", "--porcelain", "--untracked-files=all"]) != "":
            raise ReceiptError(f"dependency {name} worktree is dirty")
        submodules = subprocess.run(
            ["git", "submodule", "status", "--recursive"],
            cwd=dependency_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if submodules.returncode != 0 or any(
            line and line[0] != " " for line in submodules.stdout.decode(errors="replace").splitlines()
        ):
            raise ReceiptError(f"dependency {name} has unpinned nested submodules")
        dependencies[name] = dict(entry)
    if not dependencies:
        raise ReceiptError("dependency lock is empty")
    return dependencies


def _source_rows_digest(rows: Sequence[Mapping[str, str]], label: str) -> str:
    if not rows:
        raise ReceiptError(f"{label} source set is empty")
    encoded = json.dumps(list(rows), sort_keys=True, separators=(",", ":")).encode()
    return _sha(encoded)


def _standard_json_input(build_info: Mapping[str, Any]) -> Dict[str, Any]:
    compiler_input = _object(build_info.get("input"), "build-info input")
    if compiler_input.get("language") != "Solidity":
        raise ReceiptError("build-info language must be Solidity")
    return {
        "language": "Solidity",
        "sources": deepcopy(_object(compiler_input.get("sources"), "build-info input.sources")),
        "settings": deepcopy(_object(compiler_input.get("settings"), "build-info input.settings")),
    }


def _verify_build_info_sources(
    build_info: Mapping[str, Any],
    repo: Path,
    lock_bytes: bytes,
    foundry_bytes: bytes,
    *,
    source_commit: str | None,
) -> Dict[str, Any]:
    compiler_input = _object(build_info.get("input"), "build-info input")
    sources = _object(compiler_input.get("sources"), "build-info input.sources")
    dependencies = _parse_dependency_lock(lock_bytes, repo)
    required_project_sources = {source for source, _ in BYTECODE_CONTRACTS.values()}
    if not required_project_sources.issubset(sources):
        raise ReceiptError("build-info omits a deployed project source")

    all_rows: list[Dict[str, str]] = []
    project_rows: list[Dict[str, str]] = []
    dependency_rows: list[Dict[str, str]] = []
    used_dependencies: set[str] = set()
    owner_cache: set[Path] = set()
    contracts_root = (repo / "contracts").resolve()
    for source_path in sorted(sources):
        pure_path = PurePosixPath(source_path)
        if pure_path.is_absolute() or ".." in pure_path.parts or str(pure_path) != source_path:
            raise ReceiptError(f"noncanonical compiler source path {source_path}")
        source_entry = _object(sources[source_path], f"compiler source {source_path}")
        _exact(source_entry, ("content",), f"compiler source {source_path}")
        content = source_entry.get("content")
        if not isinstance(content, str):
            raise ReceiptError(f"compiler source {source_path} has no literal content")
        content_bytes = content.encode()
        if source_path.startswith("src/"):
            if source_commit is None:
                try:
                    expected = (contracts_root / source_path).read_bytes()
                except OSError as exc:
                    raise ReceiptError(f"workspace source is missing: {source_path}") from exc
            else:
                expected = _git_raw(repo, ["show", f"{source_commit}:contracts/{source_path}"], source_path)
            row_target = project_rows
        elif source_path.startswith("lib/"):
            parts = pure_path.parts
            if len(parts) < 3 or parts[1] not in dependencies:
                raise ReceiptError(f"compiler source is outside locked dependencies: {source_path}")
            dependency = dependencies[parts[1]]
            dependency_root = (repo / str(dependency["localPath"])).resolve()
            actual_path = (contracts_root / source_path).resolve()
            try:
                actual_path.relative_to(dependency_root)
            except ValueError as exc:
                raise ReceiptError(f"dependency source escapes locked root: {source_path}") from exc
            owner_text = _git(actual_path.parent, ["rev-parse", "--show-toplevel"])
            owner_root = Path(owner_text).resolve()
            try:
                actual_path.relative_to(owner_root)
                owner_root.relative_to(dependency_root)
            except ValueError as exc:
                raise ReceiptError(f"dependency source has an unrelated Git owner: {source_path}") from exc
            if owner_root not in owner_cache:
                if _git(owner_root, ["status", "--porcelain", "--untracked-files=all"]) != "":
                    raise ReceiptError(f"dependency source owner is dirty: {owner_root}")
                owner_cache.add(owner_root)
            relative = actual_path.relative_to(owner_root).as_posix()
            _git(owner_root, ["ls-files", "--error-unmatch", relative])
            expected = _git_raw(owner_root, ["show", f"HEAD:{relative}"], source_path)
            used_dependencies.add(parts[1])
            row_target = dependency_rows
        else:
            raise ReceiptError(f"compiler source is outside Source A: {source_path}")
        if content_bytes != expected:
            raise ReceiptError(f"compiler source content differs from Source A: {source_path}")
        row = {"path": source_path, "sha256": _sha(content_bytes)}
        row_target.append(row)
        all_rows.append(row)

    commits = {name: dependencies[name]["commit"] for name in sorted(used_dependencies)}
    return {
        "inputSourcesSha256": _source_rows_digest(all_rows, "compiler input"),
        "projectSourcesSha256": _source_rows_digest(project_rows, "project"),
        "dependencySourcesSha256": _source_rows_digest(dependency_rows, "dependency"),
        "dependenciesLockSha256": _sha(lock_bytes),
        "foundryTomlSha256": _sha(foundry_bytes),
        "dependencyCommits": commits,
    }


def _compile_standard_json(build_info: Mapping[str, Any]) -> Dict[str, Any]:
    compiler_input = _standard_json_input(build_info)
    completed = subprocess.run(
        [_solc_executable(), "--standard-json"],
        input=json.dumps(compiler_input, sort_keys=True, separators=(",", ":")).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        raise ReceiptError(completed.stderr.decode(errors="replace").strip() or "solc replay failed")
    compiled = _strict_json_bytes(completed.stdout, "solc standard-json output")
    diagnostics = compiled.get("errors", [])
    if not isinstance(diagnostics, list):
        raise ReceiptError("solc output diagnostics are malformed")
    failures = [
        str(item.get("formattedMessage") or item.get("message") or "solc error")
        for item in diagnostics
        if isinstance(item, Mapping) and item.get("severity") == "error"
    ]
    if failures:
        raise ReceiptError("solc replay failed: " + " | ".join(failures[:3]))
    return compiled


def _verify_source_manifest(
    receipt: MutableMapping[str, Any], repo: Path, *, preview: bool
) -> Tuple[str | None, bytes, bytes, bytes, bytes]:
    source = _object(receipt.get("sourceManifest"), "sourceManifest")
    _exact(
        source,
        (
            "gitCommit",
            "contractsTree",
            "dependenciesLockSha256",
            "foundryTomlSha256",
            "bytecodeManifestSha256",
            "routeCandidateSha256",
        ),
        "sourceManifest",
    )
    try:
        dependencies = (repo / "dependencies.lock.json").read_bytes()
        foundry = (repo / "contracts" / "foundry.toml").read_bytes()
        bytecode_manifest = (repo / "deployments" / "bytecode" / "task10-standard.json").read_bytes()
    except OSError as exc:
        raise ReceiptError("Source A provenance file is missing") from exc
    chain_id = receipt.get("chainId")
    if chain_id == 4663:
        try:
            route_candidate = (repo / "config" / "chains" / "4663.json").read_bytes()
        except OSError as exc:
            raise ReceiptError("Task11 route candidate is missing") from exc
    elif chain_id == 46630:
        route_candidate = b"metf.phase0.synthetic-testnet-route-candidate"
    else:
        raise ReceiptError("unsupported route candidate chain")
    if (
        source.get("dependenciesLockSha256") != _sha(dependencies)
        or source.get("foundryTomlSha256") != _sha(foundry)
        or source.get("bytecodeManifestSha256") != _sha(bytecode_manifest)
        or source.get("routeCandidateSha256") != _sha(route_candidate)
    ):
        raise ReceiptError("preview provenance hashes differ from workspace files")
    if preview:
        return None, dependencies, foundry, bytecode_manifest, route_candidate
    if _git(repo, ["status", "--porcelain"]) != "":
        raise ReceiptError("source-final attestation requires a clean Git worktree")
    commit = str(receipt.get("gitCommit") or "")
    if COMMIT_RE.fullmatch(commit) is None or commit == ZERO_COMMIT:
        raise ReceiptError("source-final attestation requires a nonzero source commit")
    if _git(repo, ["rev-parse", "HEAD"]) != commit:
        raise ReceiptError("receipt source commit is not current HEAD")
    expected_tree = _git(repo, ["rev-parse", f"{commit}:contracts"])
    if source.get("gitCommit") != commit or source.get("contractsTree") != expected_tree:
        raise ReceiptError("sourceManifest commit/contracts tree mismatch")
    committed_dependencies = _git_raw(repo, ["show", f"{commit}:dependencies.lock.json"], "dependency lock")
    committed_foundry = _git_raw(repo, ["show", f"{commit}:contracts/foundry.toml"], "foundry.toml")
    committed_manifest = _git_raw(
        repo, ["show", f"{commit}:deployments/bytecode/task10-standard.json"], "bytecode manifest"
    )
    if chain_id == 4663:
        committed_candidate = _git_raw(
            repo, ["show", f"{commit}:config/chains/4663.json"], "Task11 route candidate"
        )
    else:
        committed_candidate = route_candidate
    if (
        source.get("dependenciesLockSha256") != _sha(committed_dependencies)
        or source.get("foundryTomlSha256") != _sha(committed_foundry)
        or source.get("bytecodeManifestSha256") != _sha(committed_manifest)
        or source.get("routeCandidateSha256") != _sha(committed_candidate)
    ):
        raise ReceiptError("sourceManifest committed provenance hash mismatch")
    return commit, committed_dependencies, committed_foundry, committed_manifest, committed_candidate


def _verify_route_candidate(receipt: Mapping[str, Any], candidate_bytes: bytes) -> None:
    candidate_hash = _sha(candidate_bytes)
    source = _object(receipt.get("sourceManifest"), "sourceManifest")
    if source.get("routeCandidateSha256") != candidate_hash:
        raise ReceiptError("route candidate differs from sourceManifest")
    route_candidate = _object(receipt.get("routeCandidate"), "routeCandidate")
    if route_candidate.get("manifestSha256") != "0x" + candidate_hash:
        raise ReceiptError("route candidate content hash mismatch")
    chain_id = receipt.get("chainId")
    if chain_id == 46630:
        if (
            candidate_bytes != b"metf.phase0.synthetic-testnet-route-candidate"
            or route_candidate.get("manifestType") != "metf.phase0.synthetic-testnet-route-candidate"
        ):
            raise ReceiptError("synthetic Testnet candidate domain mismatch")
        return
    if chain_id != 4663:
        raise ReceiptError("unsupported route candidate chain")

    candidate = _strict_json_bytes(candidate_bytes, "Task11 route candidate")
    _exact(
        candidate,
        (
            "schemaVersion",
            "manifestType",
            "chainId",
            "chainName",
            "rpcUrl",
            "snapshot",
            "admissionStatus",
            "routeHashStatus",
            "automatedForkGate",
            "forkTest",
            "policy",
            "infrastructure",
            "tokens",
        ),
        "Task11 route candidate",
    )
    if (
        candidate.get("schemaVersion") != 1
        or candidate.get("manifestType") != "metf.phase0.predeployment-route-candidate"
        or candidate.get("chainId") != 4663
        or candidate.get("chainName") != "Robinhood Chain"
        or candidate.get("rpcUrl") != "https://rpc.mainnet.chain.robinhood.com"
        or candidate.get("admissionStatus") != "pending"
        or candidate.get("routeHashStatus") != "pending-task10-deployment-graph"
        or candidate.get("automatedForkGate") != "passed"
    ):
        raise ReceiptError("Task11 candidate header is not canonical")
    snapshot = _object(candidate.get("snapshot"), "Task11 snapshot")
    _exact(snapshot, ("blockNumber", "blockHash", "timestampUtc"), "Task11 snapshot")
    if (
        snapshot.get("blockNumber") != route_candidate.get("snapshotBlock")
        or str(snapshot.get("blockHash") or "").lower()
        != str(route_candidate.get("snapshotBlockHash") or "").lower()
    ):
        raise ReceiptError("Task11 snapshot differs from deployment receipt")
    block_context = _object(receipt.get("blockContext"), "blockContext")
    if receipt.get("deploymentStatus") == DRY_RUN_STATUS and (
        block_context.get("kind") != "simulation"
        or block_context.get("number") != snapshot.get("blockNumber")
        or str(block_context.get("hash") or "").lower() != str(snapshot.get("blockHash") or "").lower()
    ):
        raise ReceiptError("Mainnet simulation is not pinned to the Task11 block")
    if receipt.get("deploymentStatus") in EVIDENCE_STATUSES and (
        block_context.get("kind") != "finalization"
        or _integer(block_context.get("number"), "blockContext.number") <= snapshot.get("blockNumber")
    ):
        raise ReceiptError("Mainnet deployment observation must be later than the Task11 snapshot")
    fork_test = _object(candidate.get("forkTest"), "Task11 forkTest")
    _exact(fork_test, ("path", "command", "passed", "failed", "skipped"), "Task11 forkTest")
    if (
        fork_test.get("path") != "contracts/test/fork/BasketRoutesFork.t.sol"
        or fork_test.get("command")
        != "FOUNDRY_PROFILE=routes_fork RUN_FORK=true forge test --force --match-contract BasketRoutesForkTest -vv"
        or fork_test.get("passed") != 5
        or fork_test.get("failed") != 0
        or fork_test.get("skipped") != 0
    ):
        raise ReceiptError("Task11 fork evidence is incomplete")
    policy = _object(candidate.get("policy"), "Task11 policy")
    _exact(
        policy,
        ("minimumTwalUsd", "minimumAgeSeconds", "maxHolderShareBps", "maximumRoundtripLossBps"),
        "Task11 policy",
    )
    maximum_loss = _integer(policy.get("maximumRoundtripLossBps"), "maximum roundtrip loss", 1)

    infrastructure = _object(candidate.get("infrastructure"), "Task11 infrastructure")
    _exact(infrastructure, ("weth", "v2", "v3", "v4"), "Task11 infrastructure")
    weth = _object(infrastructure.get("weth"), "Task11 WETH")
    _exact(weth, ("address", "codehash"), "Task11 WETH")
    v2 = _object(infrastructure.get("v2"), "Task11 v2")
    _exact(v2, ("router", "routerCodehash", "factory", "factoryCodehash"), "Task11 v2")
    v3 = _object(infrastructure.get("v3"), "Task11 v3")
    _exact(v3, ("router", "routerCodehash", "factory", "factoryCodehash"), "Task11 v3")
    v4 = _object(infrastructure.get("v4"), "Task11 v4")
    _exact(
        v4,
        (
            "officialDeployments",
            "poolManager",
            "poolManagerCodehash",
            "positionManager",
            "positionManagerCodehash",
            "quoter",
            "quoterCodehash",
            "stateView",
            "stateViewCodehash",
            "universalRouter",
            "universalRouterCodehash",
            "permit2",
            "permit2Codehash",
        ),
        "Task11 v4",
    )

    route_infrastructure = _object(receipt.get("routeInfrastructure"), "routeInfrastructure")
    protocol_infrastructure = _object(receipt.get("infrastructure"), "infrastructure")
    endpoint_rows = (
        (route_infrastructure, "weth", weth, "address", "codehash"),
        (route_infrastructure, "v2Router", v2, "router", "routerCodehash"),
        (route_infrastructure, "v2Factory", v2, "factory", "factoryCodehash"),
        (route_infrastructure, "v3Router", v3, "router", "routerCodehash"),
        (route_infrastructure, "v3Factory", v3, "factory", "factoryCodehash"),
        (protocol_infrastructure, "poolManager", v4, "poolManager", "poolManagerCodehash"),
        (protocol_infrastructure, "positionManager", v4, "positionManager", "positionManagerCodehash"),
        (protocol_infrastructure, "universalRouter", v4, "universalRouter", "universalRouterCodehash"),
        (protocol_infrastructure, "quoter", v4, "quoter", "quoterCodehash"),
        (protocol_infrastructure, "permit2", v4, "permit2", "permit2Codehash"),
    )
    for section, receipt_key, source_row, address_key, codehash_key in endpoint_rows:
        binding = _object(section.get(receipt_key), f"receipt endpoint {receipt_key}")
        if (
            str(binding.get("address") or "").lower() != str(source_row.get(address_key) or "").lower()
            or str(binding.get("codehash") or "").lower() != str(source_row.get(codehash_key) or "").lower()
        ):
            raise ReceiptError(f"Task11 endpoint differs from receipt: {receipt_key}")
    state_view = _object(route_candidate.get("stateView"), "routeCandidate.stateView")
    if (
        str(state_view.get("address") or "").lower() != str(v4.get("stateView") or "").lower()
        or str(state_view.get("codehash") or "").lower() != str(v4.get("stateViewCodehash") or "").lower()
    ):
        raise ReceiptError("Task11 StateView differs from receipt")

    candidate_tokens = candidate.get("tokens")
    receipt_tokens = receipt.get("tokens")
    receipt_routes = receipt.get("routes")
    if (
        not isinstance(candidate_tokens, list)
        or not isinstance(receipt_tokens, list)
        or not isinstance(receipt_routes, list)
        or len(candidate_tokens) != 5
        or len(receipt_tokens) != 5
        or len(receipt_routes) != 5
    ):
        raise ReceiptError("Task11 candidate requires exactly five routes")
    expected_symbols = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
    for index, candidate_value in enumerate(candidate_tokens):
        token = _object(candidate_value, f"Task11 token {index}")
        _exact(
            token,
            (
                "index",
                "symbol",
                "address",
                "decimals",
                "totalSupply",
                "tokenCodehash",
                "pool",
                "router",
                "route",
                "preliminaryRoundtrip",
            ),
            f"Task11 token {index}",
        )
        route = _object(token.get("route"), f"Task11 route {index}")
        _exact(route, ("venue", "router", "factory", "pool", "fee", "poolCodehash"), f"Task11 route {index}")
        roundtrip = _object(token.get("preliminaryRoundtrip"), f"Task11 roundtrip {index}")
        _exact(
            roundtrip,
            ("method", "nativeInputWei", "wethOutputWei", "lossBps", "secondAddressTransfer"),
            f"Task11 roundtrip {index}",
        )
        receipt_token = _object(receipt_tokens[index], f"receipt token {index}")
        receipt_route = _object(receipt_routes[index], f"receipt route {index}")
        if (
            token.get("index") != index
            or token.get("symbol") != expected_symbols[index]
            or str(token.get("address") or "").lower() != str(receipt_token.get("address") or "").lower()
            or token.get("decimals") != receipt_token.get("decimals")
            or _decimal_string(token.get("totalSupply"), f"Task11 totalSupply {index}", 1)
            != receipt_token.get("totalSupply")
            or str(token.get("tokenCodehash") or "").lower()
            != str(receipt_token.get("tokenCodehash") or "").lower()
            or str(token.get("pool") or "").lower() != str(route.get("pool") or "").lower()
            or str(token.get("router") or "").lower() != str(route.get("router") or "").lower()
            or receipt_route.get("index") != index
            or str(receipt_route.get("token") or "").lower() != str(token.get("address") or "").lower()
            or receipt_route.get("venue") != route.get("venue")
            or str(receipt_route.get("router") or "").lower() != str(route.get("router") or "").lower()
            or str(receipt_route.get("factory") or "").lower() != str(route.get("factory") or "").lower()
            or str(receipt_route.get("pool") or "").lower() != str(route.get("pool") or "").lower()
            or receipt_route.get("fee") != route.get("fee")
            or str(receipt_route.get("poolCodehash") or "").lower()
            != str(route.get("poolCodehash") or "").lower()
            or roundtrip.get("method") != "local-anvil-fork"
            or _decimal_string(roundtrip.get("nativeInputWei"), f"Task11 native input {index}", 1) <= 0
            or _decimal_string(roundtrip.get("wethOutputWei"), f"Task11 WETH output {index}", 1) <= 0
            or _integer(roundtrip.get("lossBps"), f"Task11 loss {index}") > maximum_loss
            or roundtrip.get("secondAddressTransfer") is not True
        ):
            raise ReceiptError(f"Task11 token/route evidence differs at index {index}")


def _verify_bytecode_manifest(
    manifest_bytes: bytes,
    build_info: Mapping[str, Any],
    compiled_output: Mapping[str, Any],
    source_binding: Mapping[str, Any],
) -> None:
    manifest = _strict_json_bytes(manifest_bytes, "standard bytecode manifest")
    _exact(
        manifest,
        (
            "manifestType",
            "schemaVersion",
            "compilerIdentity",
            "compilerSettings",
            "compilerInputSha256",
            "compilerOutputSha256",
            "sourceBinding",
            "contracts",
        ),
        "standard bytecode manifest",
    )
    settings = _object(_object(build_info.get("input"), "build-info input").get("settings"), "compiler settings")
    canonical_input = json.dumps(_standard_json_input(build_info), sort_keys=True, separators=(",", ":")).encode()
    expected_settings = {
        "evmVersion": settings.get("evmVersion"),
        "optimizer": settings.get("optimizer"),
        "viaIR": False,
        "metadata": settings.get("metadata"),
    }
    if (
        manifest.get("manifestType") != "metf.phase0.standard-creation-bytecode"
        or manifest.get("schemaVersion") != 1
        or manifest.get("compilerIdentity") != _solc_identity()
        or manifest.get("compilerSettings") != expected_settings
        or manifest.get("compilerInputSha256") != _sha(canonical_input)
        or manifest.get("compilerOutputSha256") != _compiler_output_digest(compiled_output)
        or manifest.get("sourceBinding") != source_binding
    ):
        raise ReceiptError("standard bytecode manifest is not bound to this Source A build")
    contracts = _object(manifest.get("contracts"), "standard bytecode manifest contracts")
    _exact(contracts, tuple(BYTECODE_CONTRACTS), "standard bytecode manifest contracts")
    replay = {"output": compiled_output}
    for key, (source_path, contract_name) in BYTECODE_CONTRACTS.items():
        entry = _object(contracts[key], f"standard bytecode manifest {key}")
        _exact(entry, ("sourcePath", "contractName", "creationCode", "sentinelLinks"), f"manifest {key}")
        output = _contract_output(replay, source_path, contract_name)
        creation = _object(_object(output.get("evm"), f"{key}.evm").get("bytecode"), f"{key}.bytecode")
        template, sentinels = _sentinel_link_template(
            str(creation.get("object") or ""),
            _object(creation.get("linkReferences") or {}, f"{key}.linkReferences"),
            key,
        )
        if (
            entry.get("sourcePath") != source_path
            or entry.get("contractName") != contract_name
            or entry.get("creationCode") != "0x" + bytes(template).hex()
            or entry.get("sentinelLinks") != sentinels
        ):
            raise ReceiptError(f"standard bytecode manifest entry differs from solc replay: {key}")


def _validate_binding(value: Any, label: str) -> str:
    item = _object(value, label)
    _exact(
        item,
        ("address", "codehash", "deploymentTx", "explorerUrl", "sourceVerificationStatus"),
        label,
    )
    address = _address(item.get("address"), f"{label}.address")
    _hash(item.get("codehash"), f"{label}.codehash")
    _hash(item.get("deploymentTx"), f"{label}.deploymentTx", allow_zero=True)
    if not _is_real_https_endpoint(item.get("explorerUrl")) or item.get("sourceVerificationStatus") != "pending-task18":
        raise ReceiptError(f"{label} explorer/source status is not canonical")
    return address


def _validate_binding_set(value: Any, keys: Sequence[str], label: str) -> None:
    bindings = _object(value, label)
    _exact(bindings, keys, label)
    seen = set()
    for key in keys:
        address = _validate_binding(bindings[key], f"{label}.{key}")
        if address in seen:
            raise ReceiptError(f"{label} addresses must be unique")
        seen.add(address)


def _validate_public_explorer_urls(receipt: Mapping[str, Any]) -> None:
    expected_base = {
        4663: "https://robinhoodchain.blockscout.com",
        46630: "https://explorer.testnet.chain.robinhood.com",
    }.get(receipt.get("chainId"))
    if receipt.get("explorerBaseUrl") != expected_base:
        raise ReceiptError("explorerBaseUrl is not the fixed public chain explorer")
    rows: list[Mapping[str, Any]] = [
        _object(receipt.get("deploymentFactory"), "deploymentFactory"),
        _object(_object(receipt.get("routeCandidate"), "routeCandidate").get("stateView"), "stateView"),
    ]
    for section, keys in (
        ("contracts", PROJECT_KEYS),
        ("libraries", LIBRARY_KEYS),
        ("infrastructure", INFRASTRUCTURE_KEYS),
        ("routeInfrastructure", ROUTE_INFRASTRUCTURE_KEYS),
    ):
        rows.extend(_binding(receipt, section, key) for key in keys)
    for row in rows:
        address = _address(row.get("address"), "explorer binding address")
        expected_url = f"{expected_base}/address/{address}"
        if str(row.get("explorerUrl") or "").lower() != expected_url.lower():
            raise ReceiptError("explorer URL must be the credential-free canonical address URL")


def _validate_seed_domain(receipt: Mapping[str, Any]) -> None:
    _hash(receipt.get("seedConfigHash"), "seedConfigHash")
    policy = _object(receipt.get("seedPolicy"), "seedPolicy")
    _exact(policy, ("basketEth", "lpNativeBudget"), "seedPolicy")
    basket_eth = _integer(policy.get("basketEth"), "seedPolicy.basketEth")
    lp_native_budget = _integer(policy.get("lpNativeBudget"), "seedPolicy.lpNativeBudget")
    required = _integer(receipt.get("requiredFounderNotional"), "requiredFounderNotional")
    max_signed = (1 << 127) - 1
    if basket_eth == 0 or basket_eth % 5 != 0:
        raise ReceiptError("seedPolicy.basketEth must be positive and divisible by five")
    if lp_native_budget == 0 or lp_native_budget > max_signed:
        raise ReceiptError("seedPolicy.lpNativeBudget is outside the Seed contract domain")
    if required != basket_eth + lp_native_budget:
        raise ReceiptError("requiredFounderNotional must equal both seed budgets")


def _validate_genesis_policy(receipt: Mapping[str, Any]) -> None:
    policy = _object(receipt.get("genesisPolicy"), "genesisPolicy")
    _exact(
        policy,
        ("minExecutableTranche", "minRaise", "maxRaise", "perWalletCap"),
        "genesisPolicy",
    )
    minimum_tranche = _integer(policy.get("minExecutableTranche"), "genesisPolicy.minExecutableTranche", 1)
    minimum_raise = _integer(policy.get("minRaise"), "genesisPolicy.minRaise", 1)
    maximum_raise = _integer(policy.get("maxRaise"), "genesisPolicy.maxRaise", 1)
    per_wallet_cap = _integer(policy.get("perWalletCap"), "genesisPolicy.perWalletCap", 1)
    required_raise = ((minimum_tranche * 1_000 + 98) // 99 + 499) // 500 * 500
    expected_minimum_raise = max(10**18, required_raise)
    expected_wallet_cap = min(5 * 10**17, maximum_raise // 10) // 500 * 500
    if minimum_tranche % 5 != 0:
        raise ReceiptError("genesisPolicy.minExecutableTranche is not aligned")
    if minimum_raise != expected_minimum_raise:
        raise ReceiptError("genesisPolicy.minRaise does not match the constructor domain")
    if (
        maximum_raise < minimum_raise
        or maximum_raise % 500 != 0
        or per_wallet_cap != expected_wallet_cap
        or per_wallet_cap == 0
    ):
        raise ReceiptError("genesisPolicy maxRaise/perWalletCap domain mismatch")


def _validate_deployment_derivations(receipt: Mapping[str, Any]) -> None:
    entries = _object(
        _object(receipt.get("buildAttestation"), "buildAttestation").get("contracts"),
        "buildAttestation.contracts",
    )
    factory = _address(
        _object(receipt.get("deploymentFactory"), "deploymentFactory").get("address"),
        "deploymentFactory.address",
    )
    intent = _object(receipt.get("deploymentIntent"), "deploymentIntent")
    signer = _address(intent.get("signer"), "deployment signer")
    signer_nonce = _integer(intent.get("nonce"), "deployment signer nonce")
    addresses: Dict[str, str] = {"deploymentFactory": factory}
    addresses.update(
        {
            key: _address(receipt["libraries"][key]["address"], f"libraries.{key}.address")
            for key in LIBRARY_KEYS
        }
    )
    addresses.update(
        {
            key: _address(receipt["contracts"][key]["address"], f"contracts.{key}.address")
            for key in PROJECT_KEYS
        }
    )
    bindings: Dict[str, Mapping[str, Any]] = {"deploymentFactory": receipt["deploymentFactory"]}
    bindings.update({key: receipt["libraries"][key] for key in LIBRARY_KEYS})
    bindings.update({key: receipt["contracts"][key] for key in PROJECT_KEYS})
    for key in ATTESTATION_KEYS:
        entry = _object(entries.get(key), f"attestation {key}")
        if _hash(entry.get("runtimeCodehash"), f"attestation {key} runtimeCodehash") != _hash(
            bindings[key].get("codehash"), f"binding {key} codehash"
        ):
            raise ReceiptError(f"attestation {key} runtime is not bound to its receipt address")
        runtime = _hex(entry.get("runtimeBytecode"), f"attestation {key} runtimeBytecode")
        if entry.get("runtimeCodeLength") != len(runtime):
            raise ReceiptError(f"attestation {key} runtime length mismatch")

    factory_entry = _object(entries["deploymentFactory"], "factory attestation")
    factory_deployment = _object(factory_entry.get("deployment"), "factory deployment")
    _exact(factory_deployment, ("kind", "salt", "nonce"), "factory deployment")
    if (
        factory_deployment.get("kind") != "EOA_CREATE"
        or _hash(factory_deployment.get("salt"), "factory salt", allow_zero=True) != "0x" + "00" * 32
        or factory_deployment.get("nonce") != signer_nonce
        or _rlp_create_address(signer, signer_nonce) != factory
    ):
        raise ReceiptError("factory deployment derivation mismatch")

    expected_links: Dict[str, Dict[str, str]] = {key: {} for key in ATTESTATION_KEYS}
    expected_links["genesisEscrow"] = {
        "src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation": addresses[
            "genesisSystemValidation"
        ],
        "src/libraries/GenesisVerification.sol:GenesisVerification": addresses["genesisVerification"],
    }
    expected_links["liquiditySeedEscrow"] = {
        "src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation": addresses[
            "liquiditySeedValidation"
        ]
    }
    for key in ATTESTATION_KEYS:
        links = _object(entries[key].get("links"), f"attestation {key}.links")
        normalized = {
            name: _address(value, f"attestation {key} link {name}") for name, value in links.items()
        }
        if normalized != expected_links[key]:
            raise ReceiptError(f"attestation {key} library links differ from deployed libraries")
        self_references = entries[key].get("librarySelfReferences")
        expected_self_references = (
            [{"start": 1, "length": 20, "address": addresses[key]}]
            if key in LIBRARY_KEYS
            else []
        )
        if self_references != expected_self_references:
            raise ReceiptError(f"attestation {key} library self-reference mismatch")

    hook_salt = _hash(receipt.get("hookSalt"), "hookSalt")
    digest = "0x" + "00" * 32
    for count, key in enumerate(FACTORY_DEPLOYMENT_ORDER, 1):
        expected_kind, salt_label, expected_nonce, kind_number = EXPECTED_DEPLOYMENTS[key]
        entry = _object(entries[key], f"attestation {key}")
        deployment = _object(entry.get("deployment"), f"attestation {key}.deployment")
        _exact(deployment, ("kind", "salt", "nonce"), f"attestation {key}.deployment")
        salt = _hash(deployment.get("salt"), f"attestation {key}.salt", allow_zero=True)
        expected_salt = (
            hook_salt
            if key == "feeHook"
            else (_keccak(str(salt_label).encode()) if salt_label is not None else "0x" + "00" * 32)
        )
        nonce = _integer(deployment.get("nonce"), f"attestation {key}.nonce")
        if deployment.get("kind") != expected_kind or salt != expected_salt or nonce != expected_nonce:
            raise ReceiptError(f"attestation {key} deployment domain mismatch")
        init_code_hash = _hash(entry.get("initCodeHash"), f"attestation {key}.initCodeHash")
        predicted = (
            _rlp_create_address(factory, nonce)
            if expected_kind == "CREATE"
            else _create2_address(factory, salt, init_code_hash)
        )
        if predicted != addresses[key]:
            raise ReceiptError(f"attestation {key} initcode does not derive deployed address")
        digest = _fold_deployment_digest(
            digest,
            kind_number,
            count,
            addresses[key],
            salt,
            init_code_hash,
            nonce,
        )
    if _integer(receipt.get("deploymentCount"), "deploymentCount") != len(FACTORY_DEPLOYMENT_ORDER):
        raise ReceiptError("factory deployment count mismatch")
    if digest != _hash(receipt.get("deploymentDigest"), "deploymentDigest"):
        raise ReceiptError("factory deployment digest mismatch")

    lock_entry = _object(entries["liquidityLock"], "liquidityLock attestation")
    lock_deployment = _object(lock_entry.get("deployment"), "liquidityLock deployment")
    _exact(lock_deployment, ("kind", "salt", "nonce"), "liquidityLock deployment")
    if (
        lock_deployment.get("kind") != "CREATE_FROM_SEED"
        or _hash(lock_deployment.get("salt"), "liquidityLock salt", allow_zero=True) != "0x" + "00" * 32
        or lock_deployment.get("nonce") != 1
        or _rlp_create_address(addresses["liquiditySeedEscrow"], 1) != addresses["liquidityLock"]
    ):
        raise ReceiptError("LiquidityLock address is not the SeedEscrow nonce-one child")


def validate_receipt(receipt: Mapping[str, Any]) -> None:
    _reject_authored_verification(receipt)
    if receipt.get("receiptType") != "metf.phase0.deployment" or receipt.get("schemaVersion") != 1:
        raise ReceiptError("unsupported deployment receipt")
    if receipt.get("deploymentStatus") not in SUPPORTED_DEPLOYMENT_STATUSES:
        raise ReceiptError("invalid deploymentStatus")
    if receipt.get("chainId") not in {4663, 46630}:
        raise ReceiptError("invalid chainId")
    commit = receipt.get("gitCommit")
    if not isinstance(commit, str) or COMMIT_RE.fullmatch(commit) is None:
        raise ReceiptError("gitCommit must be 40 lowercase hex")
    source = _object(receipt.get("sourceManifest"), "sourceManifest")
    _exact(
        source,
        (
            "gitCommit",
            "contractsTree",
            "dependenciesLockSha256",
            "foundryTomlSha256",
            "bytecodeManifestSha256",
            "routeCandidateSha256",
        ),
        "sourceManifest",
    )
    if source.get("gitCommit") != commit:
        raise ReceiptError("sourceManifest.gitCommit mismatch")
    if not isinstance(source.get("contractsTree"), str) or COMMIT_RE.fullmatch(source["contractsTree"]) is None:
        raise ReceiptError("sourceManifest.contractsTree must be a Git object id")
    if not isinstance(source.get("dependenciesLockSha256"), str) or SHA_RE.fullmatch(source["dependenciesLockSha256"]) is None:
        raise ReceiptError("invalid dependency lock SHA")
    if not isinstance(source.get("foundryTomlSha256"), str) or SHA_RE.fullmatch(source["foundryTomlSha256"]) is None:
        raise ReceiptError("invalid foundry SHA")
    if not isinstance(source.get("bytecodeManifestSha256"), str) or SHA_RE.fullmatch(source["bytecodeManifestSha256"]) is None:
        raise ReceiptError("invalid standard bytecode manifest SHA")
    if not isinstance(source.get("routeCandidateSha256"), str) or SHA_RE.fullmatch(source["routeCandidateSha256"]) is None:
        raise ReceiptError("invalid route candidate SHA")
    compiler = _object(receipt.get("compiler"), "compiler")
    _exact(compiler, ("version", "evmVersion", "optimizer", "viaIR"), "compiler")
    if compiler.get("version") != "0.8.26" or compiler.get("evmVersion") != "cancun":
        raise ReceiptError("compiler must be Solidity 0.8.26 / Cancun")
    if compiler.get("optimizer") != {"enabled": True, "runs": 200} or compiler.get("viaIR") is not False:
        raise ReceiptError("compiler must use the standard non-viaIR O200 pipeline")
    _validate_binding_set(receipt.get("contracts"), PROJECT_KEYS, "contracts")
    _validate_binding_set(receipt.get("libraries"), LIBRARY_KEYS, "libraries")
    _validate_binding_set(receipt.get("infrastructure"), INFRASTRUCTURE_KEYS, "infrastructure")
    _validate_binding_set(
        receipt.get("routeInfrastructure"), ROUTE_INFRASTRUCTURE_KEYS, "routeInfrastructure"
    )
    route_candidate = _object(receipt.get("routeCandidate"), "routeCandidate")
    _exact(
        route_candidate,
        ("manifestType", "manifestSha256", "snapshotBlock", "snapshotBlockHash", "stateView"),
        "routeCandidate",
    )
    expected_candidate_type = (
        "metf.phase0.predeployment-route-candidate"
        if receipt.get("chainId") == 4663
        else "metf.phase0.synthetic-testnet-route-candidate"
    )
    if route_candidate.get("manifestType") != expected_candidate_type:
        raise ReceiptError("route candidate manifest type mismatch")
    _hash(route_candidate.get("manifestSha256"), "routeCandidate.manifestSha256")
    snapshot_block = _integer(route_candidate.get("snapshotBlock"), "routeCandidate.snapshotBlock", 1)
    _hash(route_candidate.get("snapshotBlockHash"), "routeCandidate.snapshotBlockHash")
    block_context = _object(receipt.get("blockContext"), "blockContext")
    _exact(block_context, ("kind", "number", "hash", "timestamp"), "blockContext")
    block_number = _integer(block_context.get("number"), "blockContext.number")
    _hash(block_context.get("hash"), "blockContext.hash")
    _integer(block_context.get("timestamp"), "blockContext.timestamp", 1)
    status = receipt.get("deploymentStatus")
    if status == DRY_RUN_STATUS and block_context.get("kind") != "simulation":
        raise ReceiptError("dry-run receipt requires a simulation block context")
    if status in EVIDENCE_STATUSES and (
        block_context.get("kind") != "finalization" or block_number <= snapshot_block
    ):
        raise ReceiptError("deployment evidence requires a later observation block context")
    state_view = _object(route_candidate.get("stateView"), "routeCandidate.stateView")
    state_view_address = _validate_binding(state_view, "routeCandidate.stateView")
    factory = _object(receipt.get("deploymentFactory"), "deploymentFactory")
    factory_address = _validate_binding(factory, "deploymentFactory")
    _validate_public_explorer_urls(receipt)
    intent = _object(receipt.get("deploymentIntent"), "deploymentIntent")
    _exact(intent, ("signer", "nonce", "predictedFactory", "factoryInitCodeHash"), "deploymentIntent")
    signer = _address(intent.get("signer"), "deploymentIntent.signer")
    nonce = _integer(intent.get("nonce"), "deploymentIntent.nonce")
    predicted_factory = _address(intent.get("predictedFactory"), "deploymentIntent.predictedFactory")
    if predicted_factory != factory_address or _rlp_create_address(signer, nonce) != factory_address:
        raise ReceiptError("deployment signer/nonce does not derive deploymentFactory")
    factory_init_hash = _hash(intent.get("factoryInitCodeHash"), "deploymentIntent.factoryInitCodeHash")
    all_addresses = []
    for section, keys in (
        ("contracts", PROJECT_KEYS),
        ("libraries", LIBRARY_KEYS),
        ("infrastructure", INFRASTRUCTURE_KEYS),
        ("routeInfrastructure", ROUTE_INFRASTRUCTURE_KEYS),
    ):
        all_addresses.extend(str(receipt[section][key]["address"]).lower() for key in keys)
    all_addresses.append(factory_address)
    all_addresses.append(state_view_address)
    all_addresses.append(signer)
    if len(set(all_addresses)) != len(all_addresses):
        raise ReceiptError("factory, project, library and infrastructure addresses must be globally unique")
    roles = _object(receipt.get("roles"), "roles")
    role_keys = ("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder")
    _exact(roles, role_keys, "roles")
    role_addresses = [_address(roles.get(key), f"roles.{key}") for key in role_keys]
    if len(set(role_addresses)) != len(role_addresses) or set(role_addresses) & set(all_addresses):
        raise ReceiptError("roles must be unique and outside the deployment graph")
    if receipt.get("chainId") == 4663 and (
        _is_mainnet_sentinel(signer) or any(_is_mainnet_sentinel(role) for role in role_addresses)
    ):
        raise ReceiptError("Mainnet roles and deployment signer may not use sentinel addresses")
    tokens = receipt.get("tokens")
    if not isinstance(tokens, list) or len(tokens) != 5:
        raise ReceiptError("exactly five tokens required")
    if [item.get("symbol") for item in tokens if isinstance(item, Mapping)] != ["CASHCAT", "DIH", "ARROW", "MARIAN", "4663"]:
        raise ReceiptError("token order mismatch")
    token_addresses = []
    for index, token_value in enumerate(tokens):
        token = _object(token_value, f"token {index}")
        if token.get("index") != index:
            raise ReceiptError("token index mismatch")
        token_addresses.append(_address(token.get("address"), f"token {index} address"))
        _integer(token.get("decimals"), f"token {index} decimals")
        _integer(token.get("totalSupply"), f"token {index} totalSupply", 1)
        _hash(token.get("tokenCodehash"), f"token {index} tokenCodehash")
    if len(set(token_addresses)) != 5 or set(token_addresses) & (set(all_addresses) | set(role_addresses)):
        raise ReceiptError("basket token addresses must be unique and outside the system graph")
    routes = receipt.get("routes")
    if not isinstance(routes, list) or len(routes) != 5:
        raise ReceiptError("exactly five routes required")
    pools = []
    for index, route_value in enumerate(routes):
        route = _object(route_value, f"route {index}")
        if route.get("index") != index or str(route.get("token") or "").lower() != token_addresses[index]:
            raise ReceiptError("route order/token mismatch")
        venue = route.get("venue")
        fee = _integer(route.get("fee"), f"route {index} fee")
        if (venue == "v2" and fee != 0) or (venue == "v3" and not 0 < fee < 1_000_000):
            raise ReceiptError("route venue/fee mismatch")
        pool = _address(route.get("pool"), f"route {index} pool")
        router = _address(route.get("router"), f"route {index} router")
        factory_endpoint = _address(route.get("factory"), f"route {index} factory")
        expected_router_key = "v2Router" if venue == "v2" else "v3Router"
        expected_factory_key = "v2Factory" if venue == "v2" else "v3Factory"
        if (
            router != str(receipt["routeInfrastructure"][expected_router_key]["address"]).lower()
            or factory_endpoint != str(receipt["routeInfrastructure"][expected_factory_key]["address"]).lower()
        ):
            raise ReceiptError("route router/factory endpoint mismatch")
        _hash(route.get("poolCodehash"), f"route {index} poolCodehash")
        pools.append(pool)
    if len(set(pools)) != 5 or set(pools) & (set(all_addresses) | set(token_addresses) | set(role_addresses)):
        raise ReceiptError("route pools must be unique and outside system/token nodes")
    _hash(receipt.get("routeHash"), "routeHash")
    _validate_seed_domain(receipt)
    _validate_genesis_policy(receipt)
    _hash(receipt.get("systemCommitment"), "systemCommitment")
    _hash(receipt.get("hookSalt"), "hookSalt")
    if _integer(receipt.get("deploymentCount"), "deploymentCount", 1) != 10:
        raise ReceiptError("deploymentCount must be exactly ten factory children")
    _hash(receipt.get("deploymentDigest"), "deploymentDigest")
    _require_derived_graph_hash(receipt)
    canonical = _object(receipt.get("canonicalPoolKey"), "canonicalPoolKey")
    if canonical.get("currency0") != "0x" + "00" * 20 or canonical.get("fee") != 3000 or canonical.get("tickSpacing") != 60:
        raise ReceiptError("canonical pool key mismatch")
    if str(canonical.get("currency1") or "").lower() != str(receipt["contracts"]["metf"]["address"]).lower():
        raise ReceiptError("canonical pool does not bind mETF")
    if str(canonical.get("hooks") or "").lower() != str(receipt["contracts"]["feeHook"]["address"]).lower():
        raise ReceiptError("canonical pool does not bind FeeHook")
    if int(str(canonical["hooks"]), 16) & ((1 << 14) - 1) != 0x20CC:
        raise ReceiptError("FeeHook address does not encode exact 0x20cc permissions")
    _hash(canonical.get("poolId"), "canonicalPoolKey.poolId")
    attestation = _object(receipt.get("buildAttestation"), "buildAttestation")
    _exact(
        attestation,
        (
            "format",
            "status",
            "contracts",
            "compilerInputSha256",
            "compilerOutputSha256",
            "compilerIdentity",
            "compilerSettings",
            "sourceBinding",
            "bytecodeManifestSha256",
        ),
        "buildAttestation",
    )
    if attestation.get("format") != "metf.solc-standard-json-replay-v1" or attestation.get("status") not in {"reconstructed-preview", "reconstructed-final"}:
        raise ReceiptError("build attestation is not reconstructed")
    if attestation.get("compilerIdentity") != CANONICAL_SOLC_IDENTITY:
        raise ReceiptError("build attestation compiler identity is not canonical")
    for field in ("compilerInputSha256", "compilerOutputSha256"):
        if not isinstance(attestation.get(field), str) or SHA_RE.fullmatch(attestation[field]) is None:
            raise ReceiptError(f"invalid buildAttestation.{field}")
    entries = _object(attestation.get("contracts"), "buildAttestation.contracts")
    _exact(entries, ATTESTATION_KEYS, "buildAttestation.contracts")
    for key in ATTESTATION_KEYS:
        entry = _object(entries[key], f"attestation {key}")
        _exact(entry, ATTESTED_ARTIFACT_KEYS, f"attestation {key}")
        expected_source, expected_contract = BYTECODE_CONTRACTS[key]
        if entry.get("sourcePath") != expected_source or entry.get("contractName") != expected_contract:
            raise ReceiptError(f"attestation {key} source identity mismatch")
        _hash(entry.get("creationCodeKeccak256"), f"attestation {key} creation hash")
        _hash(entry.get("initCodeHash"), f"attestation {key} initcode hash")
        runtime_hash = _hash(entry.get("runtimeCodehash"), f"attestation {key} runtime hash")
        runtime = _hex(entry.get("runtimeBytecode"), f"attestation {key} runtime")
        if _keccak(runtime) != runtime_hash:
            raise ReceiptError(f"attestation {key} runtime hash mismatch")
        if not isinstance(entry.get("immutableReferences"), list):
            raise ReceiptError(f"attestation {key} immutable references missing")
        for reference_field in (
            "creationLinkReferences",
            "runtimeLinkReferences",
            "librarySelfReferences",
            "immutableReferences",
        ):
            references = entry.get(reference_field)
            if not isinstance(references, list):
                raise ReceiptError(f"attestation {key} {reference_field} missing")
            for index, reference_value in enumerate(references):
                reference = _object(reference_value, f"attestation {key} {reference_field}[{index}]")
                if reference_field in ("creationLinkReferences", "runtimeLinkReferences"):
                    allowed = ("library", "start", "length", "address")
                elif reference_field == "librarySelfReferences":
                    allowed = ("start", "length", "address")
                else:
                    allowed = ("astId", "start", "length", "value")
                _exact(reference, allowed, f"attestation {key} {reference_field}[{index}]")
        _integer(entry.get("creationCodeLength"), f"attestation {key} creationCodeLength", 1)
        _integer(entry.get("runtimeCodeLength"), f"attestation {key} runtimeCodeLength", 1)
    source_binding = _object(attestation.get("sourceBinding"), "buildAttestation.sourceBinding")
    _exact(
        source_binding,
        (
            "inputSourcesSha256",
            "projectSourcesSha256",
            "dependencySourcesSha256",
            "dependenciesLockSha256",
            "foundryTomlSha256",
            "dependencyCommits",
        ),
        "buildAttestation.sourceBinding",
    )
    for field in ("inputSourcesSha256", "projectSourcesSha256", "dependencySourcesSha256"):
        if not isinstance(source_binding.get(field), str) or SHA_RE.fullmatch(source_binding[field]) is None:
            raise ReceiptError(f"invalid buildAttestation.sourceBinding.{field}")
    if (
        source_binding.get("dependenciesLockSha256") != source.get("dependenciesLockSha256")
        or source_binding.get("foundryTomlSha256") != source.get("foundryTomlSha256")
        or attestation.get("bytecodeManifestSha256") != source.get("bytecodeManifestSha256")
    ):
        raise ReceiptError("build attestation provenance differs from sourceManifest")
    dependency_commits = _object(source_binding.get("dependencyCommits"), "dependency commits")
    if not dependency_commits or any(
        not isinstance(name, str) or not isinstance(commit_id, str) or COMMIT_RE.fullmatch(commit_id) is None
        for name, commit_id in dependency_commits.items()
    ):
        raise ReceiptError("build attestation dependency commits are invalid")
    attested_settings = _object(attestation.get("compilerSettings"), "buildAttestation.compilerSettings")
    _exact(attested_settings, ("evmVersion", "optimizer", "viaIR", "metadata"), "buildAttestation.compilerSettings")
    if (
        attested_settings.get("evmVersion") != "cancun"
        or attested_settings.get("optimizer") != {"enabled": True, "runs": 200}
        or attested_settings.get("viaIR") is not False
    ):
        raise ReceiptError("build attestation compiler settings mismatch")
    factory_attestation = _object(entries["deploymentFactory"], "factory attestation")
    if _hash(factory_attestation.get("initCodeHash"), "factory attestation initCodeHash") != factory_init_hash:
        raise ReceiptError("deploymentIntent factory initcode hash mismatch")
    factory_args = _hex(factory_attestation.get("constructorArgs"), "factory constructor args")
    if len(factory_args) != 32 or "0x" + factory_args[-20:].hex() != signer:
        raise ReceiptError("factory constructor does not bind deployment signer")
    deployment = _object(factory_attestation.get("deployment"), "factory deployment")
    if deployment.get("kind") != "EOA_CREATE" or deployment.get("nonce") != nonce:
        raise ReceiptError("factory attestation does not bind EOA CREATE nonce")
    _validate_deployment_derivations(receipt)
    attestation_status = attestation.get("status")
    transaction_hashes = [factory.get("deploymentTx")]
    for section, keys in (("contracts", PROJECT_KEYS), ("libraries", LIBRARY_KEYS)):
        transaction_hashes.extend(receipt[section][key].get("deploymentTx") for key in keys)
    if status in EVIDENCE_STATUSES:
        if status == UNTRUSTED_RPC_STATUS and (commit == ZERO_COMMIT or attestation_status != "reconstructed-final"):
            raise ReceiptError("remote RPC evidence requires nonzero Source A and final reconstruction")
        if any(int(str(tx_hash), 16) == 0 for tx_hash in transaction_hashes):
            raise ReceiptError("deployment evidence requires nonzero deployment transaction hashes")
        _validate_finalization_evidence(receipt)
    else:
        if attestation_status not in {"reconstructed-preview", "reconstructed-final"}:
            raise ReceiptError("dry-run receipt must contain reconstructed Source A")
        if attestation_status == "reconstructed-final" and commit == ZERO_COMMIT:
            raise ReceiptError("source-final dry-run receipt requires a nonzero Git commit")
        if "finalizationEvidence" in receipt:
            raise ReceiptError("dry-run receipt may not contain finalization evidence")
        if receipt.get("transactions") != _transaction_rows(receipt):
            raise ReceiptError("dry-run transaction plan is not the exact zero-evidence plan")
    quote = _object(receipt.get("quoteService"), "quoteService")
    _exact(quote, ("status", "endpoint", "serviceVersion", "evidenceSha256"), "quoteService")
    if quote != PENDING_QUOTE_SERVICE:
        raise ReceiptError("quote service stays pending until Task 18 supplies an allowlisted version-bound live proof")


def _is_real_https_endpoint(value: Any) -> bool:
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return False
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return False
    host = parsed.hostname.lower()
    return not (
        host in {"localhost", "example.com", "example.org", "example.net"}
        or host.endswith((".invalid", ".example", ".test", ".localhost"))
    )


def _is_local_rehearsal_rpc(value: Any) -> bool:
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return False
    parsed = urlparse(value)
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.port is not None
        and parsed.username is None
        and parsed.password is None
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


def _hex_quantity(value: Any, label: str) -> int:
    if not isinstance(value, str) or HEX_QUANTITY_RE.fullmatch(value) is None:
        raise ReceiptError(f"{label} must be a canonical lowercase hex quantity")
    return int(value, 16)


def _quantity(value: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReceiptError("negative JSON-RPC quantity")
    return hex(value)


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _archive_digest(archive: Mapping[str, Any]) -> str:
    without_digest = dict(archive)
    without_digest.pop("archiveSha256", None)
    return _sha(_canonical_json(without_digest))


def _strict_json_string(value: Any, label: str) -> Dict[str, Any]:
    if not isinstance(value, str):
        raise ReceiptError(f"{label} must be an embedded JSON string")
    return _strict_json_bytes(value.encode(), label)


def _archive_index(archive: Mapping[str, Any], expected_chain_id: int) -> Dict[Tuple[str, str], Any]:
    _exact(
        archive,
        (
            "archiveType",
            "schemaVersion",
            "chainId",
            "trustStatus",
            "rpcUrl",
            "capturedAtUtc",
            "verificationBlockHash",
            "transactionHashes",
            "records",
            "archiveSha256",
        ),
        "finalizationEvidence",
    )
    trust_status = archive.get("trustStatus")
    rpc_url = archive.get("rpcUrl")
    if (
        archive.get("archiveType") != "metf.rpc-finalization-archive"
        or archive.get("schemaVersion") != 1
        or archive.get("chainId") != expected_chain_id
        or trust_status not in {LOCAL_ARCHIVE_TRUST, UNTRUSTED_ARCHIVE_TRUST}
    ):
        raise ReceiptError("finalization RPC archive header is invalid")
    if trust_status == UNTRUSTED_ARCHIVE_TRUST and rpc_url != PUBLIC_RPC_URLS.get(expected_chain_id):
        raise ReceiptError("remote archive must name the public Robinhood RPC origin")
    if trust_status == LOCAL_ARCHIVE_TRUST and not _is_local_rehearsal_rpc(rpc_url):
        raise ReceiptError("local rehearsal archive must use a loopback RPC origin")
    captured_at = archive.get("capturedAtUtc")
    if not isinstance(captured_at, str):
        raise ReceiptError("finalization capture time is missing")
    try:
        parsed_time = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReceiptError("finalization capture time is not ISO-8601") from exc
    if parsed_time.tzinfo is None:
        raise ReceiptError("finalization capture time must include a timezone")
    _hash(archive.get("verificationBlockHash"), "verificationBlockHash")
    tx_hashes = archive.get("transactionHashes")
    if not isinstance(tx_hashes, list) or len(tx_hashes) != 24:
        raise ReceiptError("finalization archive requires exactly 24 transaction hashes")
    normalized_hashes = [_hash(value, f"transactionHashes[{index}]") for index, value in enumerate(tx_hashes)]
    if len(set(normalized_hashes)) != len(normalized_hashes):
        raise ReceiptError("finalization transaction hashes must be unique")
    digest = archive.get("archiveSha256")
    if not isinstance(digest, str) or SHA_RE.fullmatch(digest) is None or digest != _archive_digest(archive):
        raise ReceiptError("finalization archive digest mismatch")
    records = archive.get("records")
    if not isinstance(records, list) or not records:
        raise ReceiptError("finalization archive records are missing")
    index: Dict[Tuple[str, str], Any] = {}
    for expected_sequence, record_value in enumerate(records, 1):
        record = _object(record_value, f"RPC record {expected_sequence}")
        _exact(
            record,
            (
                "sequence",
                "method",
                "params",
                "requestJson",
                "requestSha256",
                "responseJson",
                "responseSha256",
            ),
            f"RPC record {expected_sequence}",
        )
        method = record.get("method")
        params = record.get("params")
        if record.get("sequence") != expected_sequence or not isinstance(method, str) or not isinstance(params, list):
            raise ReceiptError("RPC archive record order/method/params mismatch")
        request_json = record.get("requestJson")
        response_json = record.get("responseJson")
        if (
            not isinstance(request_json, str)
            or record.get("requestSha256") != _sha(request_json.encode())
            or not isinstance(response_json, str)
            or record.get("responseSha256") != _sha(response_json.encode())
        ):
            raise ReceiptError("RPC archive raw request/response digest mismatch")
        request_value = _strict_json_string(request_json, f"RPC request {expected_sequence}")
        _exact(request_value, ("jsonrpc", "id", "method", "params"), f"RPC request {expected_sequence}")
        if request_value != {
            "jsonrpc": "2.0",
            "id": expected_sequence,
            "method": method,
            "params": params,
        }:
            raise ReceiptError("RPC archived request does not match its closed envelope")
        response_value = _strict_json_string(response_json, f"RPC response {expected_sequence}")
        _exact(response_value, ("jsonrpc", "id", "result"), f"RPC response {expected_sequence}")
        if response_value.get("jsonrpc") != "2.0" or response_value.get("id") != expected_sequence:
            raise ReceiptError("RPC archived response id/version mismatch")
        key = (method, _canonical_json(params).decode())
        if key in index:
            raise ReceiptError("duplicate RPC archive request")
        index[key] = response_value.get("result")
    return index


def _rpc_result(
    index: Mapping[Tuple[str, str], Any], method: str, params: Sequence[Any], consumed: set[Tuple[str, str]]
) -> Any:
    key = (method, _canonical_json(list(params)).decode())
    if key not in index or key in consumed:
        raise ReceiptError(f"missing or duplicate archived RPC evidence: {method} {list(params)!r}")
    consumed.add(key)
    return index[key]


def _result_object(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ReceiptError(f"{label} RPC result must be an object")
    return value


def _validate_deployment_call(input_bytes: bytes, expected: ExpectedTransaction) -> None:
    if expected.method == "deployCreate":
        selector = _selector("deployCreate(bytes,address)")
        head_words = 2
        if input_bytes[:4] != selector or len(input_bytes) < 4 + head_words * 32 + 32:
            raise ReceiptError(f"{expected.action} calldata selector/length mismatch")
        if int.from_bytes(input_bytes[4:36], "big") != 64:
            raise ReceiptError(f"{expected.action} bytes offset is not canonical")
        expected_address = "0x" + input_bytes[4 + 44 : 4 + 64].hex()
        salt = "0x" + "00" * 32
        tail = 4 + 64
    elif expected.method == "deployCreate2":
        selector = _selector("deployCreate2(bytes,bytes32,address)")
        head_words = 3
        if input_bytes[:4] != selector or len(input_bytes) < 4 + head_words * 32 + 32:
            raise ReceiptError(f"{expected.action} calldata selector/length mismatch")
        if int.from_bytes(input_bytes[4:36], "big") != 96:
            raise ReceiptError(f"{expected.action} bytes offset is not canonical")
        salt = "0x" + input_bytes[36:68].hex()
        expected_address = "0x" + input_bytes[4 + 76 : 4 + 96].hex()
        tail = 4 + 96
    else:
        raise ReceiptError("not a factory deployment call")
    length = int.from_bytes(input_bytes[tail : tail + 32], "big")
    padded_end = tail + 32 + ((length + 31) // 32) * 32
    if padded_end != len(input_bytes):
        raise ReceiptError(f"{expected.action} dynamic initcode length is not canonical")
    init_code = input_bytes[tail + 32 : tail + 32 + length]
    if any(input_bytes[tail + 32 + length : padded_end]):
        raise ReceiptError(f"{expected.action} ABI padding is nonzero")
    if (
        expected_address.lower() != str(expected.expected_address).lower()
        or salt.lower() != str(expected.salt).lower()
        or _keccak(init_code) != expected.init_code_hash
    ):
        raise ReceiptError(f"{expected.action} initcode/salt/expected-address binding mismatch")
    if expected.method == "deployCreate":
        canonical = (
            selector
            + _word_int(64, "deployCreate offset")
            + _word_address(expected.expected_address, "deployCreate expected")
            + _word_int(length, "deployCreate length")
            + init_code
            + bytes((-length) % 32)
        )
    else:
        canonical = (
            selector
            + _word_int(96, "deployCreate2 offset")
            + _word_hash(expected.salt, "deployCreate2 salt", allow_zero=True)
            + _word_address(expected.expected_address, "deployCreate2 expected")
            + _word_int(length, "deployCreate2 length")
            + init_code
            + bytes((-length) % 32)
        )
    if input_bytes != canonical:
        raise ReceiptError(f"{expected.action} calldata is not canonical ABI")


def _runtime_binding(receipt: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    if key == "deploymentFactory":
        return _object(receipt.get("deploymentFactory"), "deploymentFactory")
    if key in LIBRARY_KEYS:
        return _binding(receipt, "libraries", key)
    return _binding(receipt, "contracts", key)


def _validate_finalization_evidence(receipt: Mapping[str, Any]) -> None:
    archive = _object(receipt.get("finalizationEvidence"), "finalizationEvidence")
    chain_id = _integer(receipt.get("chainId"), "chainId")
    index = _archive_index(archive, chain_id)
    expected_status = (
        LOCAL_REHEARSAL_STATUS
        if archive.get("trustStatus") == LOCAL_ARCHIVE_TRUST
        else UNTRUSTED_RPC_STATUS
    )
    if receipt.get("deploymentStatus") != expected_status:
        raise ReceiptError("deployment status overstates the archived RPC trust domain")
    consumed: set[Tuple[str, str]] = set()
    if _hex_quantity(_rpc_result(index, "eth_chainId", [], consumed), "eth_chainId result") != chain_id:
        raise ReceiptError("archived RPC chainId differs from receipt")
    plan = _derive_transaction_plan(receipt)
    tx_hashes = [_hash(value, f"transactionHashes[{i}]") for i, value in enumerate(archive["transactionHashes"])]
    signer = _address(_object(receipt.get("deploymentIntent"), "deploymentIntent").get("signer"), "signer")
    signer_nonce = _integer(_object(receipt.get("deploymentIntent"), "deploymentIntent").get("nonce"), "nonce")
    factory = _address(_object(receipt.get("deploymentFactory"), "deploymentFactory").get("address"), "factory")
    transaction_evidence: Dict[int, Tuple[str, int, str]] = {}
    block_pairs: set[Tuple[int, str]] = set()
    artifact_txs: Dict[str, str] = {}
    previous_position = (-1, -1)
    for sequence, (expected, tx_hash) in enumerate(zip(plan, tx_hashes), 1):
        tx = _result_object(
            _rpc_result(index, "eth_getTransactionByHash", [tx_hash], consumed), f"transaction {sequence}"
        )
        receipt_result = _result_object(
            _rpc_result(index, "eth_getTransactionReceipt", [tx_hash], consumed), f"transaction receipt {sequence}"
        )
        tx_from = _address(tx.get("from"), f"transaction {sequence} from")
        tx_to = tx.get("to")
        tx_input = _hex(tx.get("input"), f"transaction {sequence} input")
        tx_block_hash = _hash(tx.get("blockHash"), f"transaction {sequence} blockHash")
        tx_block_number = _hex_quantity(tx.get("blockNumber"), f"transaction {sequence} blockNumber")
        tx_index = _hex_quantity(tx.get("transactionIndex"), f"transaction {sequence} transactionIndex")
        if (
            _hash(tx.get("hash"), f"transaction {sequence} hash") != tx_hash
            or tx_from != signer
            or _hex_quantity(tx.get("nonce"), f"transaction {sequence} nonce") != signer_nonce + sequence - 1
            or _hex_quantity(tx.get("value"), f"transaction {sequence} value") != 0
            or _hex_quantity(tx.get("chainId"), f"transaction {sequence} chainId") != chain_id
        ):
            raise ReceiptError(f"transaction {sequence} signer/nonce/value/chain binding mismatch")
        if (tx_block_number, tx_index) <= previous_position:
            raise ReceiptError("finalization transactions are not in strict nonce/mining order")
        previous_position = (tx_block_number, tx_index)
        if sequence == 1:
            if tx_to is not None or _keccak(tx_input) != expected.init_code_hash:
                raise ReceiptError("factory creation transaction is not the exact EOA CREATE initcode")
        else:
            if _address(tx_to, f"transaction {sequence} to") != factory:
                raise ReceiptError(f"transaction {sequence} is not a controller-to-factory call")
            if expected.method in {"deployCreate", "deployCreate2"}:
                _validate_deployment_call(tx_input, expected)
            elif tx_input != expected.input_bytes:
                raise ReceiptError(f"{expected.action} calldata differs from the exact transaction plan")
        receipt_to = receipt_result.get("to")
        receipt_contract = receipt_result.get("contractAddress")
        if (
            _hash(receipt_result.get("transactionHash"), f"receipt {sequence} transactionHash") != tx_hash
            or _hash(receipt_result.get("blockHash"), f"receipt {sequence} blockHash") != tx_block_hash
            or _hex_quantity(receipt_result.get("blockNumber"), f"receipt {sequence} blockNumber")
            != tx_block_number
            or _hex_quantity(receipt_result.get("transactionIndex"), f"receipt {sequence} transactionIndex")
            != tx_index
            or _address(receipt_result.get("from"), f"receipt {sequence} from") != signer
            or _hex_quantity(receipt_result.get("status"), f"receipt {sequence} status") != 1
        ):
            raise ReceiptError(f"transaction receipt {sequence} is not successful or does not match")
        if sequence == 1:
            if receipt_to is not None or _address(receipt_contract, "factory contractAddress") != factory:
                raise ReceiptError("factory creation receipt does not bind contractAddress")
        elif _address(receipt_to, f"receipt {sequence} to") != factory or receipt_contract is not None:
            raise ReceiptError(f"factory call receipt {sequence} target/contractAddress mismatch")
        transaction_evidence[sequence] = (tx_hash, tx_block_number, tx_block_hash)
        block_pairs.add((tx_block_number, tx_block_hash))
        if expected.artifact is not None:
            artifact_txs[expected.artifact] = tx_hash

    verification_hash = _hash(archive.get("verificationBlockHash"), "verificationBlockHash")
    header_by_hash: Dict[str, Tuple[int, int]] = {}
    for block_hash in sorted({pair[1] for pair in block_pairs} | {verification_hash}):
        header = _result_object(
            _rpc_result(index, "eth_getBlockByHash", [block_hash, False], consumed), f"block {block_hash}"
        )
        number = _hex_quantity(header.get("number"), f"block {block_hash} number")
        timestamp = _hex_quantity(header.get("timestamp"), f"block {block_hash} timestamp")
        if _hash(header.get("hash"), f"block {block_hash} hash") != block_hash or timestamp == 0:
            raise ReceiptError("archived block header hash/timestamp mismatch")
        header_by_hash[block_hash] = (number, timestamp)
    for number, block_hash in block_pairs:
        if header_by_hash.get(block_hash, (None, None))[0] != number:
            raise ReceiptError("transaction block number/hash differs from archived header")

    seal_hash = transaction_evidence[len(plan)][2]
    seal_number, seal_timestamp = header_by_hash[seal_hash]
    verification_number, verification_timestamp = header_by_hash[verification_hash]
    block_context = _object(receipt.get("blockContext"), "blockContext")
    if block_context != {
        "kind": "finalization",
        "number": seal_number,
        "hash": seal_hash,
        "timestamp": seal_timestamp,
    }:
        raise ReceiptError("finalization block context is not the successful seal block header")
    if verification_number < seal_number or verification_timestamp < seal_timestamp:
        raise ReceiptError("runtime verification block predates factory sealing")

    attestation_entries = _object(
        _object(receipt.get("buildAttestation"), "buildAttestation").get("contracts"),
        "buildAttestation.contracts",
    )
    verification_tag = _quantity(verification_number)
    for key in FINALIZATION_RUNTIME_KEYS:
        binding = _runtime_binding(receipt, key)
        address = _address(binding.get("address"), f"{key} address")
        runtime_hex = _rpc_result(index, "eth_getCode", [address, verification_tag], consumed)
        runtime = _hex(runtime_hex, f"eth_getCode {key}")
        attested_runtime = _hex(
            _object(attestation_entries.get(key), f"attestation {key}").get("runtimeBytecode"),
            f"attestation {key} runtimeBytecode",
        )
        if not runtime or runtime != attested_runtime or _keccak(runtime) != _hash(
            binding.get("codehash"), f"{key} binding codehash"
        ):
            raise ReceiptError(f"archived runtime code differs for {key}")
    if len(consumed) != len(index):
        raise ReceiptError("finalization archive contains unconsumed RPC records")
    if receipt.get("transactions") != _transaction_rows(receipt, transaction_evidence):
        raise ReceiptError("deployment transaction summary differs from archived RPC evidence")
    if _hash(_object(receipt.get("deploymentFactory"), "deploymentFactory").get("deploymentTx"), "factory tx") != artifact_txs["deploymentFactory"]:
        raise ReceiptError("factory deploymentTx differs from archived evidence")
    for section, keys in (("libraries", LIBRARY_KEYS), ("contracts", PROJECT_KEYS)):
        for key in keys:
            expected_tx = artifact_txs["liquiditySeedEscrow"] if key == "liquidityLock" else artifact_txs[key]
            if _hash(_binding(receipt, section, key).get("deploymentTx"), f"{key} deploymentTx") != expected_tx:
                raise ReceiptError(f"{key} deploymentTx differs from archived evidence")


def _materialize_finalization(
    source_receipt: Mapping[str, Any], archive: Mapping[str, Any]
) -> Dict[str, Any]:
    if source_receipt.get("deploymentStatus") != DRY_RUN_STATUS:
        raise ReceiptError("finalize input must be a dry-run receipt")
    attestation = _object(source_receipt.get("buildAttestation"), "buildAttestation")
    index = _archive_index(archive, _integer(source_receipt.get("chainId"), "chainId"))
    trust_status = archive.get("trustStatus")
    if trust_status == LOCAL_ARCHIVE_TRUST:
        if attestation.get("status") not in {"reconstructed-preview", "reconstructed-final"}:
            raise ReceiptError("local rehearsal requires a Source-A reconstruction")
        evidence_status = LOCAL_REHEARSAL_STATUS
    else:
        if attestation.get("status") != "reconstructed-final" or source_receipt.get("gitCommit") == ZERO_COMMIT:
            raise ReceiptError("remote RPC observation requires a clean nonzero Source-A commit")
        evidence_status = UNTRUSTED_RPC_STATUS
    consumed: set[Tuple[str, str]] = set()
    # Read only the normalized transaction/header fields needed to construct the final object;
    # validate_receipt replays and consumes the complete archive afterward.
    tx_evidence: Dict[int, Tuple[str, int, str]] = {}
    tx_hashes = archive.get("transactionHashes")
    if not isinstance(tx_hashes, list):
        raise ReceiptError("finalization transaction hash plan missing")
    for sequence, tx_hash_value in enumerate(tx_hashes, 1):
        tx_hash = _hash(tx_hash_value, f"transactionHashes[{sequence - 1}]")
        tx = _result_object(
            _rpc_result(index, "eth_getTransactionByHash", [tx_hash], consumed), f"transaction {sequence}"
        )
        tx_evidence[sequence] = (
            tx_hash,
            _hex_quantity(tx.get("blockNumber"), f"transaction {sequence} blockNumber"),
            _hash(tx.get("blockHash"), f"transaction {sequence} blockHash"),
        )
    seal_hash = tx_evidence[len(tx_hashes)][2]
    seal_header = _result_object(
        _rpc_result(index, "eth_getBlockByHash", [seal_hash, False], consumed), "seal block"
    )
    final = deepcopy(source_receipt)
    final["deploymentStatus"] = evidence_status
    final["blockContext"] = {
        "kind": "finalization",
        "number": _hex_quantity(seal_header.get("number"), "seal block number"),
        "hash": _hash(seal_header.get("hash"), "seal block hash"),
        "timestamp": _hex_quantity(seal_header.get("timestamp"), "seal block timestamp"),
    }
    final["transactions"] = _transaction_rows(final, tx_evidence)
    final["finalizationEvidence"] = deepcopy(archive)
    final["quoteService"] = deepcopy(PENDING_QUOTE_SERVICE)
    _object(final.get("deploymentFactory"), "deploymentFactory")["deploymentTx"] = tx_hashes[0]
    deployment_sequence = {expected.artifact: sequence for sequence, expected in enumerate(_derive_transaction_plan(final), 1) if expected.artifact}
    for section, keys in (("libraries", LIBRARY_KEYS), ("contracts", PROJECT_KEYS)):
        for key in keys:
            source_key = "liquiditySeedEscrow" if key == "liquidityLock" else key
            _object(_object(final.get(section), section).get(key), f"{section}.{key}")["deploymentTx"] = tx_hashes[
                deployment_sequence[source_key] - 1
            ]
    validate_receipt(final)
    return final


def _capture_rpc_record(
    rpc_url: str, sequence: int, method: str, params: Sequence[Any], *, timeout: float = 30.0
) -> Tuple[Dict[str, Any], Any]:
    request_value = {"jsonrpc": "2.0", "id": sequence, "method": method, "params": list(params)}
    request_json = _canonical_json(request_value).decode()
    http_request = urllib_request.Request(
        rpc_url,
        data=request_json.encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(http_request, timeout=timeout) as response:
            response_bytes = response.read()
    except (OSError, urllib_error.URLError) as exc:
        raise ReceiptError(f"JSON-RPC capture failed for {method}") from exc
    try:
        response_json = response_bytes.decode()
    except UnicodeDecodeError as exc:
        raise ReceiptError(f"JSON-RPC response is not UTF-8 for {method}") from exc
    response_value = _strict_json_bytes(response_bytes, f"JSON-RPC response {sequence}")
    _exact(response_value, ("jsonrpc", "id", "result"), f"JSON-RPC response {sequence}")
    if response_value.get("jsonrpc") != "2.0" or response_value.get("id") != sequence:
        raise ReceiptError(f"JSON-RPC response id mismatch for {method}")
    record = {
        "sequence": sequence,
        "method": method,
        "params": list(params),
        "requestJson": request_json,
        "requestSha256": _sha(request_json.encode()),
        "responseJson": response_json,
        "responseSha256": _sha(response_bytes),
    }
    return record, response_value.get("result")


def capture_finalization_archive(
    receipt_path: Path,
    tx_hashes_path: Path,
    rpc_url: str,
    verification_block_hash: str,
    output_path: Path,
    repo: Path,
    build_info_path: Path,
    *,
    local_rehearsal: bool = False,
) -> None:
    receipt = _read_json(receipt_path, "source-final deployment receipt")
    validate_receipt(receipt)
    verify_source_attestation(receipt, build_info_path, repo)
    attestation_status = _object(receipt.get("buildAttestation"), "buildAttestation").get("status")
    if receipt.get("deploymentStatus") != DRY_RUN_STATUS:
        raise ReceiptError("capture-finalization requires a dry-run receipt")
    if local_rehearsal:
        if not _is_local_rehearsal_rpc(rpc_url):
            raise ReceiptError("local rehearsal capture requires an explicit loopback RPC")
        trust_status = LOCAL_ARCHIVE_TRUST
    else:
        if attestation_status != "reconstructed-final" or receipt.get("gitCommit") == ZERO_COMMIT:
            raise ReceiptError("remote capture requires a source-final dry-run receipt")
        if rpc_url != PUBLIC_RPC_URLS.get(receipt.get("chainId")):
            raise ReceiptError("remote capture only archives the public Robinhood RPC origin")
        trust_status = UNTRUSTED_ARCHIVE_TRUST
    tx_plan = _read_json(tx_hashes_path, "transaction hash plan")
    _exact(tx_plan, ("schemaVersion", "transactionHashes"), "transaction hash plan")
    transaction_hashes = tx_plan.get("transactionHashes")
    if tx_plan.get("schemaVersion") != 1 or not isinstance(transaction_hashes, list):
        raise ReceiptError("transaction hash plan is invalid")
    transaction_hashes = [
        _hash(value, f"transactionHashes[{index}]") for index, value in enumerate(transaction_hashes)
    ]
    if len(transaction_hashes) != len(_derive_transaction_plan(receipt)) or len(set(transaction_hashes)) != len(
        transaction_hashes
    ):
        raise ReceiptError("transaction hash plan must contain 24 unique hashes in exact plan order")
    verification_hash = _hash(verification_block_hash, "verification block hash")
    records: List[Dict[str, Any]] = []

    def capture(method: str, params: Sequence[Any]) -> Any:
        record, result = _capture_rpc_record(rpc_url, len(records) + 1, method, params)
        records.append(record)
        return result

    chain_id = _integer(receipt.get("chainId"), "chainId")
    if _hex_quantity(capture("eth_chainId", []), "captured chainId") != chain_id:
        raise ReceiptError("capture RPC chainId differs from receipt")
    block_hashes = {verification_hash}
    for tx_hash in transaction_hashes:
        tx = _result_object(capture("eth_getTransactionByHash", [tx_hash]), f"transaction {tx_hash}")
        capture("eth_getTransactionReceipt", [tx_hash])
        block_hashes.add(_hash(tx.get("blockHash"), f"transaction {tx_hash} blockHash"))
    headers: Dict[str, Mapping[str, Any]] = {}
    for block_hash in sorted(block_hashes):
        headers[block_hash] = _result_object(
            capture("eth_getBlockByHash", [block_hash, False]), f"block {block_hash}"
        )
    verification_header = headers[verification_hash]
    if _hash(verification_header.get("hash"), "verification block hash") != verification_hash:
        raise ReceiptError("verification block RPC response hash mismatch")
    verification_tag = _quantity(
        _hex_quantity(verification_header.get("number"), "verification block number")
    )
    for key in FINALIZATION_RUNTIME_KEYS:
        address = _address(_runtime_binding(receipt, key).get("address"), f"{key} address")
        capture("eth_getCode", [address, verification_tag])
    archive: Dict[str, Any] = {
        "archiveType": "metf.rpc-finalization-archive",
        "schemaVersion": 1,
        "chainId": chain_id,
        "trustStatus": trust_status,
        "rpcUrl": rpc_url,
        "capturedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "verificationBlockHash": verification_hash,
        "transactionHashes": transaction_hashes,
        "records": records,
    }
    archive["archiveSha256"] = _archive_digest(archive)
    _archive_index(archive, chain_id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(archive, sort_keys=True, indent=2) + "\n")


def finalize_receipt(
    receipt_path: Path,
    archive_path: Path,
    output_path: Path,
    schema_path: Path,
    repo: Path,
    build_info_path: Path,
) -> None:
    receipt = _read_json(receipt_path, "source-final deployment receipt")
    archive = _read_json(archive_path, "finalization RPC archive")
    validate_receipt(receipt)
    verify_source_attestation(receipt, build_info_path, repo)
    final = _materialize_finalization(receipt, archive)
    verify_source_attestation(final, build_info_path, repo)
    validate_schema_file(final, schema_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(final, sort_keys=True, indent=2) + "\n")


def _materialize_core_runtime(
    entry: MutableMapping[str, Any], key: str, core_path: Path
) -> None:
    _exact(
        entry,
        (
            "sourcePath",
            "contractName",
            "constructorArgs",
            "creationCodeKeccak256",
            "initCodeHash",
            "runtimeCodehash",
            "runtimeFile",
            "runtimeFileSha256",
            "links",
            "deployment",
        ),
        f"captured core artifact {key}",
    )
    runtime_file = entry.get("runtimeFile")
    expected_path = Path(str(core_path) + f".{key}.runtime")
    if not isinstance(runtime_file, str) or Path(runtime_file).name != expected_path.name:
        raise ReceiptError(f"captured runtime path mismatch for {key}")
    if expected_path.is_symlink() or not expected_path.is_file():
        raise ReceiptError(f"captured runtime is missing or symlinked for {key}")
    try:
        runtime = expected_path.read_bytes()
    except OSError as exc:
        raise ReceiptError(f"captured runtime cannot be read for {key}") from exc
    runtime_sha = entry.get("runtimeFileSha256")
    if (
        not isinstance(runtime_sha, str)
        or HASH_RE.fullmatch(runtime_sha) is None
        or runtime_sha.lower() != "0x" + _sha(runtime)
    ):
        raise ReceiptError(f"captured runtime SHA mismatch for {key}")
    if _keccak(runtime) != _hash(entry.get("runtimeCodehash"), f"captured runtime hash {key}"):
        raise ReceiptError(f"captured runtime codehash mismatch for {key}")
    del entry["runtimeFile"]
    del entry["runtimeFileSha256"]
    entry["runtimeBytecode"] = "0x" + runtime.hex()


def _derive_source_attestation(
    receipt: Mapping[str, Any],
    build_info: Mapping[str, Any],
    repo: Path,
    *,
    preview: bool,
    core_path: Path | None = None,
) -> Dict[str, Any]:
    """Rebuild the complete attestation from Source A and compare no authored trust flag.

    `core_path` is supplied only while converting the Solidity runtime capture. For every
    later validation the embedded runtime is reconstructed again from the compiler output,
    declared links and immutable references.
    """

    source_commit, lock_bytes, foundry_bytes, manifest_bytes, candidate_bytes = _verify_source_manifest(
        receipt, repo, preview=preview
    )
    _verify_route_candidate(receipt, candidate_bytes)
    source_binding = _verify_build_info_sources(
        build_info,
        repo,
        lock_bytes,
        foundry_bytes,
        source_commit=source_commit,
    )
    compiler = _object(receipt.get("compiler"), "compiler")
    settings = _object(_object(build_info.get("input"), "build-info input").get("settings"), "compiler settings")
    if (
        build_info.get("solcVersion") != "0.8.26"
        or settings.get("evmVersion") != compiler.get("evmVersion")
        or settings.get("viaIR") is not compiler.get("viaIR")
        or settings.get("optimizer") != compiler.get("optimizer")
    ):
        raise ReceiptError("build-info compiler settings differ from receipt")

    compiled_output = _compile_standard_json(build_info)
    _verify_bytecode_manifest(
        manifest_bytes,
        build_info,
        compiled_output,
        source_binding,
    )
    expected_runtime_graph, expected_link_graph = _derive_expected_runtime_graph(
        receipt, compiled_output
    )

    supplied_attestation = _object(receipt.get("buildAttestation"), "buildAttestation")
    supplied_entries = _object(supplied_attestation.get("contracts"), "buildAttestation.contracts")
    _exact(supplied_entries, ATTESTATION_KEYS, "buildAttestation.contracts")
    rebuilt_entries: Dict[str, Any] = {}
    for key in ATTESTATION_KEYS:
        entry = deepcopy(_object(supplied_entries[key], f"attestation {key}"))
        if core_path is not None:
            _materialize_core_runtime(entry, key, core_path)
        source_path = entry.get("sourcePath")
        contract_name = entry.get("contractName")
        expected_source, expected_contract = BYTECODE_CONTRACTS[key]
        if source_path != expected_source or contract_name != expected_contract:
            raise ReceiptError(f"attestation {key} source identity differs from Source A")
        expected_args = _expected_constructor_args(receipt, key)
        if _hex(entry.get("constructorArgs"), f"attestation {key}.constructorArgs") != expected_args:
            raise ReceiptError(f"attestation {key} constructor args differ from the closed graph")
        _attest_contract(
            entry,
            _contract_output({"output": compiled_output}, source_path, contract_name),
            key,
            expected_link_graph[key],
            expected_runtime_graph[key],
        )
        rebuilt_entries[key] = entry

    canonical_input = json.dumps(_standard_json_input(build_info), sort_keys=True, separators=(",", ":")).encode()
    return {
        "format": "metf.solc-standard-json-replay-v1",
        "status": "reconstructed-preview" if preview else "reconstructed-final",
        "contracts": rebuilt_entries,
        "compilerInputSha256": _sha(canonical_input),
        "compilerOutputSha256": _compiler_output_digest(compiled_output),
        "compilerIdentity": _solc_identity(),
        "compilerSettings": {
            "evmVersion": settings.get("evmVersion"),
            "optimizer": settings.get("optimizer"),
            "viaIR": settings.get("viaIR"),
            "metadata": settings.get("metadata"),
        },
        "sourceBinding": source_binding,
        "bytecodeManifestSha256": _sha(manifest_bytes),
    }


def verify_source_attestation(
    receipt: Mapping[str, Any], build_info_path: Path, repo: Path
) -> None:
    _require_derived_graph_hash(receipt)
    attestation = _object(receipt.get("buildAttestation"), "buildAttestation")
    status = attestation.get("status")
    if status not in {"reconstructed-preview", "reconstructed-final"}:
        raise ReceiptError("Source-A validation requires a reconstructed attestation")
    build_info = _read_json(build_info_path, "solc build-info")
    expected = _derive_source_attestation(
        receipt,
        build_info,
        repo,
        preview=status == "reconstructed-preview",
    )
    if attestation != expected:
        raise ReceiptError("deployment attestation differs from a fresh Source-A replay")


def attest(core_path: Path, build_info_path: Path, output_path: Path, repo: Path, *, preview: bool) -> None:
    receipt = _read_json(core_path, "core receipt")
    _require_derived_graph_hash(receipt)
    build_info = _read_json(build_info_path, "solc build-info")
    _reject_authored_verification(receipt)
    attestation = _object(receipt.get("buildAttestation"), "buildAttestation")
    if attestation.get("format") != "metf.solc-standard-json-replay-v1" or attestation.get("status") != "core-runtime-captured":
        raise ReceiptError("input is not a core runtime receipt")
    rebuilt = deepcopy(receipt)
    rebuilt["buildAttestation"] = _derive_source_attestation(
        receipt, build_info, repo, preview=preview, core_path=core_path
    )
    rebuilt["transactions"] = _transaction_rows(rebuilt)
    validate_receipt(rebuilt)
    validate_schema_file(rebuilt, repo / "deployments" / "schema.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(rebuilt, sort_keys=True, indent=2) + "\n")


def prepare_bytecode(build_info_path: Path, output_path: Path, repo: Path) -> None:
    build_info = _read_json(build_info_path, "solc build-info")
    settings = _object(_object(build_info.get("input"), "build-info input").get("settings"), "compiler settings")
    if (
        build_info.get("solcVersion") != "0.8.26"
        or settings.get("evmVersion") != "cancun"
        or settings.get("viaIR") not in (False, None)
        or settings.get("optimizer") != {"enabled": True, "runs": 200}
    ):
        raise ReceiptError("bytecode manifest requires standard Solidity 0.8.26/Cancun/O200")
    try:
        lock_bytes = (repo / "dependencies.lock.json").read_bytes()
        foundry_bytes = (repo / "contracts" / "foundry.toml").read_bytes()
    except OSError as exc:
        raise ReceiptError("bytecode manifest provenance input is missing") from exc
    source_binding = _verify_build_info_sources(
        build_info, repo, lock_bytes, foundry_bytes, source_commit=None
    )
    compiled_output = _compile_standard_json(build_info)
    replay = {"output": compiled_output}
    contracts: Dict[str, Any] = {}
    for key, (source, contract) in BYTECODE_CONTRACTS.items():
        output = _contract_output(replay, source, contract)
        creation = _object(_object(output.get("evm"), f"{key}.evm").get("bytecode"), f"{key}.bytecode")
        template, sentinels = _sentinel_link_template(
            str(creation.get("object") or ""),
            _object(creation.get("linkReferences") or {}, f"{key}.linkReferences"),
            key,
        )
        contracts[key] = {
            "sourcePath": source,
            "contractName": contract,
            "creationCode": "0x" + bytes(template).hex(),
            "sentinelLinks": sentinels,
        }
    manifest = {
        "manifestType": "metf.phase0.standard-creation-bytecode",
        "schemaVersion": 1,
        "compilerIdentity": _solc_identity(),
        "compilerSettings": {
            "evmVersion": settings.get("evmVersion"),
            "optimizer": settings.get("optimizer"),
            "viaIR": False,
            "metadata": settings.get("metadata"),
        },
        "compilerInputSha256": _sha(
            json.dumps(_standard_json_input(build_info), sort_keys=True, separators=(",", ":")).encode()
        ),
        "compilerOutputSha256": _compiler_output_digest(compiled_output),
        "sourceBinding": source_binding,
        "contracts": contracts,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    attest_parser = subparsers.add_parser("attest")
    attest_parser.add_argument("--core", type=Path, required=True)
    attest_parser.add_argument("--build-info", type=Path, required=True)
    attest_parser.add_argument("--output", type=Path, required=True)
    attest_parser.add_argument(
        "--repo", "--repo-root", dest="repo", type=Path, default=Path(__file__).resolve().parents[2]
    )
    attest_parser.add_argument("--preview", action="store_true")
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("receipt", type=Path, nargs="?")
    validate_parser.add_argument("--receipt", dest="receipt_option", type=Path)
    validate_parser.add_argument("--build-info", type=Path, required=True)
    validate_parser.add_argument("--schema", type=Path, default=Path(__file__).resolve().parents[2] / "deployments" / "schema.json")
    validate_parser.add_argument(
        "--repo", "--repo-root", dest="repo", type=Path, default=Path(__file__).resolve().parents[2]
    )
    bytecode_parser = subparsers.add_parser("prepare-bytecode")
    bytecode_parser.add_argument("--build-info", type=Path, required=True)
    bytecode_parser.add_argument("--output", type=Path, required=True)
    bytecode_parser.add_argument(
        "--repo", "--repo-root", dest="repo", type=Path, default=Path(__file__).resolve().parents[2]
    )
    capture_parser = subparsers.add_parser("capture-finalization")
    capture_parser.add_argument("--receipt", type=Path, required=True)
    capture_parser.add_argument("--tx-hashes", type=Path, required=True)
    capture_parser.add_argument("--rpc-url", required=True)
    capture_parser.add_argument("--verification-block-hash", required=True)
    capture_parser.add_argument("--build-info", type=Path, required=True)
    capture_parser.add_argument("--local-anvil-rehearsal", action="store_true")
    capture_parser.add_argument("--output", type=Path, required=True)
    capture_parser.add_argument(
        "--repo", "--repo-root", dest="repo", type=Path, default=Path(__file__).resolve().parents[2]
    )
    finalize_parser = subparsers.add_parser("finalize")
    finalize_parser.add_argument("--receipt", type=Path, required=True)
    finalize_parser.add_argument("--rpc-archive", type=Path, required=True)
    finalize_parser.add_argument("--build-info", type=Path, required=True)
    finalize_parser.add_argument("--output", type=Path, required=True)
    finalize_parser.add_argument(
        "--repo", "--repo-root", dest="repo", type=Path, default=Path(__file__).resolve().parents[2]
    )
    finalize_parser.add_argument(
        "--schema",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "deployments" / "schema.json",
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "attest":
            attest(args.core, args.build_info, args.output, args.repo.resolve(), preview=args.preview)
        elif args.command == "prepare-bytecode":
            prepare_bytecode(args.build_info, args.output, args.repo.resolve())
        elif args.command == "capture-finalization":
            capture_finalization_archive(
                args.receipt,
                args.tx_hashes,
                args.rpc_url,
                args.verification_block_hash,
                args.output,
                args.repo.resolve(),
                args.build_info,
                local_rehearsal=args.local_anvil_rehearsal,
            )
        elif args.command == "finalize":
            finalize_receipt(
                args.receipt,
                args.rpc_archive,
                args.output,
                args.schema,
                args.repo.resolve(),
                args.build_info,
            )
        else:
            if args.receipt is not None and args.receipt_option is not None:
                raise ReceiptError("provide the validation receipt either positionally or via --receipt, not both")
            receipt_path = args.receipt_option or args.receipt
            if receipt_path is None:
                raise ReceiptError("validation requires a receipt path")
            receipt = _read_json(receipt_path, "deployment receipt")
            validate_receipt(receipt)
            validate_schema_file(receipt, args.schema)
            verify_source_attestation(receipt, args.build_info, args.repo.resolve())
    except ReceiptError as exc:
        print(f"deployment receipt error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
