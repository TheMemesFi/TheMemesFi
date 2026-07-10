"""Strict Ethereum/EIP-2718 receipt-trie reconstruction.

The Robinhood RPC exposes ``eth_getBlockReceipts``.  Reconstructing the trie
and matching the block header's ``receiptsRoot`` turns a factory creation log
into block-header-authenticated evidence instead of trusting an isolated RPC
log response.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .rpc import keccak256


class ReceiptTrieError(ValueError):
    pass


def rlp_encode(value: Any) -> bytes:
    if isinstance(value, int):
        if value < 0:
            raise ReceiptTrieError("RLP integer must be non-negative")
        value = b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")
    if isinstance(value, bytes):
        if len(value) == 1 and value[0] < 0x80:
            return value
        if len(value) < 56:
            return bytes((0x80 + len(value),)) + value
        length = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
        return bytes((0xB7 + len(length),)) + length + value
    if isinstance(value, (list, tuple)):
        payload = b"".join(rlp_encode(item) for item in value)
        if len(payload) < 56:
            return bytes((0xC0 + len(payload),)) + payload
        length = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
        return bytes((0xF7 + len(length),)) + length + payload
    raise ReceiptTrieError("unsupported RLP value")


def _hex_bytes(value: Any, label: str, length: int = 0) -> bytes:
    if not isinstance(value, str) or not value.startswith("0x") or len(value[2:]) % 2:
        raise ReceiptTrieError("{} is not canonical hex bytes".format(label))
    try:
        raw = bytes.fromhex(value[2:])
    except ValueError as exc:
        raise ReceiptTrieError("{} is malformed hex".format(label)) from exc
    if length and len(raw) != length:
        raise ReceiptTrieError("{} must be {} bytes".format(label, length))
    return raw


def _hex_int(value: Any, label: str) -> int:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise ReceiptTrieError("{} is not a hex integer".format(label))
    try:
        number = int(value, 16)
    except ValueError as exc:
        raise ReceiptTrieError("{} is malformed".format(label)) from exc
    if number < 0 or value.lower() != hex(number):
        raise ReceiptTrieError("{} is not a canonical hex integer".format(label))
    return number


def encode_receipt(receipt: Mapping[str, Any]) -> bytes:
    status_value = receipt.get("status")
    if status_value is None:
        first = _hex_bytes(receipt.get("root"), "receipt root", 32)
    else:
        status = _hex_int(status_value, "receipt status")
        if status not in (0, 1):
            raise ReceiptTrieError("receipt status must be zero or one")
        first = status
    cumulative = _hex_int(
        receipt.get("cumulativeGasUsed"), "receipt cumulativeGasUsed"
    )
    bloom = _hex_bytes(receipt.get("logsBloom"), "receipt logsBloom", 256)
    logs_value = receipt.get("logs")
    if not isinstance(logs_value, list):
        raise ReceiptTrieError("receipt logs must be an array")
    logs = []
    for log in logs_value:
        if not isinstance(log, Mapping):
            raise ReceiptTrieError("receipt log must be an object")
        topics_value = log.get("topics")
        if not isinstance(topics_value, list):
            raise ReceiptTrieError("receipt log topics must be an array")
        logs.append(
            [
                _hex_bytes(log.get("address"), "receipt log address", 20),
                [
                    _hex_bytes(topic, "receipt log topic", 32)
                    for topic in topics_value
                ],
                _hex_bytes(log.get("data"), "receipt log data"),
            ]
        )
    payload = rlp_encode([first, cumulative, bloom, logs])
    receipt_type = _hex_int(receipt.get("type", "0x0"), "receipt type")
    if receipt_type == 0:
        return payload
    if receipt_type >= 0x80:
        raise ReceiptTrieError("typed receipt type must fit one EIP-2718 byte")
    return bytes((receipt_type,)) + payload


def _nibbles(raw: bytes) -> Tuple[int, ...]:
    return tuple(part for byte in raw for part in (byte >> 4, byte & 0x0F))


def _compact(path: Sequence[int], leaf: bool) -> bytes:
    if any(value < 0 or value > 15 for value in path):
        raise ReceiptTrieError("trie path nibble is invalid")
    flag = 2 if leaf else 0
    nibbles = list(path)
    if len(nibbles) % 2:
        nibbles.insert(0, flag + 1)
    else:
        nibbles[0:0] = [flag, 0]
    return bytes(
        (nibbles[index] << 4) | nibbles[index + 1]
        for index in range(0, len(nibbles), 2)
    )


def _reference(node: Any) -> bytes:
    encoded = rlp_encode(node)
    return encoded if len(encoded) < 32 else keccak256(encoded)


def _build_node(items: Sequence[Tuple[Tuple[int, ...], bytes]], depth: int) -> Any:
    if not items:
        return b""
    if len(items) == 1:
        key, value = items[0]
        return [_compact(key[depth:], True), value]
    common = 0
    while all(
        depth + common < len(key)
        and key[depth + common] == items[0][0][depth + common]
        for key, _value in items
    ):
        common += 1
    if common:
        child = _build_node(items, depth + common)
        return [_compact(items[0][0][depth : depth + common], False), _reference(child)]
    branch: List[bytes] = [b""] * 17
    groups: Dict[int, List[Tuple[Tuple[int, ...], bytes]]] = {}
    for key, value in items:
        if depth == len(key):
            if branch[16]:
                raise ReceiptTrieError("duplicate trie key")
            branch[16] = value
        else:
            groups.setdefault(key[depth], []).append((key, value))
    for nibble, group in groups.items():
        branch[nibble] = _reference(_build_node(group, depth + 1))
    return branch


def receipts_root(receipts: Sequence[Mapping[str, Any]]) -> str:
    if not isinstance(receipts, list) or not receipts:
        raise ReceiptTrieError("block receipts must be a non-empty array")
    indexed: Dict[int, bytes] = {}
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            raise ReceiptTrieError("block receipt must be an object")
        index = _hex_int(receipt.get("transactionIndex"), "transactionIndex")
        if index in indexed:
            raise ReceiptTrieError("transactionIndex is duplicated")
        indexed[index] = encode_receipt(receipt)
    if set(indexed) != set(range(len(indexed))):
        raise ReceiptTrieError("transactionIndex coverage is incomplete")
    items = [
        (_nibbles(rlp_encode(index)), indexed[index])
        for index in range(len(indexed))
    ]
    return "0x" + keccak256(rlp_encode(_build_node(items, 0))).hex()


def block_header_hash(block: Mapping[str, Any]) -> str:
    """Reconstruct an Ethereum-family execution header hash from RPC fields."""

    values: List[Any] = [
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
            raise ReceiptTrieError("block header optional fields have a gap")
        values.append(
            _hex_int(block[name], name)
            if kind == "int"
            else _hex_bytes(block[name], name, length)
        )
    return "0x" + keccak256(rlp_encode(values)).hex()
