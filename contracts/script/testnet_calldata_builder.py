#!/usr/bin/env python3
"""Build exact 24-call deployment calldata from a Forge core receipt.

Unlike the production receipt finalizer, this helper also accepts the explicitly
non-production Task-18 harness manifest. It does not execute or send anything.
Every linked creation byte and constructor argument is checked against the core
receipt before calldata is returned.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping

from deployment_receipt import (
    ReceiptError,
    _address,
    _derive_transaction_plan,
    _hash,
    _hex,
    _keccak,
    _object,
    _selector,
    _word_address,
    _word_hash,
    _word_int,
)


def _linked_init_code(
    core_receipt: Mapping[str, Any], manifest: Mapping[str, Any], artifact: str
) -> bytes:
    manifest_entry = _object(
        _object(manifest.get("contracts"), "manifest contracts").get(artifact),
        f"manifest {artifact}",
    )
    core_entry = _object(
        _object(
            _object(core_receipt.get("buildAttestation"), "buildAttestation").get(
                "contracts"
            ),
            "buildAttestation.contracts",
        ).get(artifact),
        f"core attestation {artifact}",
    )
    creation = _hex(manifest_entry.get("creationCode"), f"manifest {artifact} creationCode")
    sentinels = _object(manifest_entry.get("sentinelLinks") or {}, f"manifest {artifact} sentinels")
    links = _object(core_entry.get("links") or {}, f"core {artifact} links")
    if set(sentinels) != set(links):
        raise ReceiptError(f"{artifact} core links differ from the selected manifest")
    for source_name, sentinel_value in sentinels.items():
        sentinel = bytes.fromhex(_address(sentinel_value, f"{artifact} sentinel {source_name}")[2:])
        linked = bytes.fromhex(_address(links[source_name], f"{artifact} link {source_name}")[2:])
        occurrences = creation.count(sentinel)
        if occurrences <= 0:
            raise ReceiptError(f"{artifact} link sentinel is absent from creation code")
        creation = creation.replace(sentinel, linked)
    if _keccak(creation) != _hash(
        core_entry.get("creationCodeKeccak256"), f"core {artifact} creation hash"
    ):
        raise ReceiptError(f"{artifact} linked creation code differs from the Forge simulation")
    constructor_args = _hex(core_entry.get("constructorArgs"), f"core {artifact} constructor args")
    init_code = creation + constructor_args
    if _keccak(init_code) != _hash(core_entry.get("initCodeHash"), f"core {artifact} init hash"):
        raise ReceiptError(f"{artifact} initcode differs from the Forge simulation")
    return init_code


def build_graph_calldata(
    core_receipt: Mapping[str, Any], manifest: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    """Return the exact graph envelopes without signing or execution."""

    if core_receipt.get("chainId") != 46_630:
        raise ReceiptError("Task-18 calldata builder accepts only chain 46630")
    if manifest.get("manifestType") != "metf.phase0.standard-creation-bytecode":
        raise ReceiptError("Task-18 calldata builder requires a standard bytecode manifest")
    factory = _address(
        _object(core_receipt.get("deploymentFactory"), "deploymentFactory").get("address"),
        "deploymentFactory.address",
    )
    rows: List[Dict[str, Any]] = []
    for sequence, expected in enumerate(_derive_transaction_plan(core_receipt), 1):
        if expected.artifact is not None:
            init_code = _linked_init_code(core_receipt, manifest, expected.artifact)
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
            elif expected.method == "deployCreate2":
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
                raise ReceiptError(f"unsupported deployment method: {expected.method}")
        else:
            if expected.input_bytes is None:
                raise ReceiptError(f"transaction {sequence} has no exact calldata")
            data = expected.input_bytes
            target = factory
        rows.append(
            {
                "sequence": sequence,
                "action": expected.action,
                "callTarget": target,
                "calldata": "0x" + data.hex(),
                "calldataKeccak": _keccak(data),
                "valueWei": 0,
            }
        )
    if len(rows) != 24:
        raise ReceiptError("deployment calldata builder did not produce exactly 24 calls")
    return rows
