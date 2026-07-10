"""Minimal Ethereum Merkle-Patricia-Trie proof verifier.

The admission scanner must not treat the ``codeHash`` returned next to an
``eth_getProof`` response as an independent fact.  This module verifies the
account proof against the state root of the pinned block and decodes the
account RLP itself.  It intentionally implements only the strict subset needed
for EIP-1186 account proofs and has no third-party dependency.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .rpc import keccak256


Rlp = Union[bytes, List["Rlp"]]


class ProofVerificationError(ValueError):
    pass


@dataclass(frozen=True)
class VerifiedAccount:
    nonce: int
    balance: int
    storage_root: str
    code_hash: str


EMPTY_CODE_HASH = "0x" + keccak256(b"").hex()
EMPTY_TRIE_ROOT = "0x" + keccak256(bytes((0x80,))).hex()


def _decode_length(raw: bytes, offset: int, size: int) -> Tuple[int, int]:
    if size <= 0 or offset + size > len(raw):
        raise ProofVerificationError("RLP length-of-length is malformed")
    encoded = raw[offset : offset + size]
    if encoded[0] == 0:
        raise ProofVerificationError("RLP length has a leading zero")
    length = int.from_bytes(encoded, "big")
    if length < 56:
        raise ProofVerificationError("RLP long form is non-canonical")
    return length, offset + size


def _decode_item(raw: bytes, offset: int) -> Tuple[Rlp, int]:
    if offset >= len(raw):
        raise ProofVerificationError("RLP item is truncated")
    prefix = raw[offset]
    if prefix <= 0x7F:
        return bytes((prefix,)), offset + 1
    if prefix <= 0xB7:
        length = prefix - 0x80
        start = offset + 1
        end = start + length
        if end > len(raw):
            raise ProofVerificationError("RLP string is truncated")
        value = raw[start:end]
        if length == 1 and value and value[0] <= 0x7F:
            raise ProofVerificationError("RLP string is non-canonical")
        return value, end
    if prefix <= 0xBF:
        length, start = _decode_length(raw, offset + 1, prefix - 0xB7)
        end = start + length
        if end > len(raw):
            raise ProofVerificationError("RLP long string is truncated")
        return raw[start:end], end
    if prefix <= 0xF7:
        length = prefix - 0xC0
        start = offset + 1
    else:
        length, start = _decode_length(raw, offset + 1, prefix - 0xF7)
    end = start + length
    if end > len(raw):
        raise ProofVerificationError("RLP list is truncated")
    values: List[Rlp] = []
    cursor = start
    while cursor < end:
        value, cursor = _decode_item(raw, cursor)
        values.append(value)
    if cursor != end:
        raise ProofVerificationError("RLP list length is inconsistent")
    return values, end


def decode_rlp(raw: bytes) -> Rlp:
    if not isinstance(raw, bytes) or not raw:
        raise ProofVerificationError("RLP must be non-empty bytes")
    value, end = _decode_item(raw, 0)
    if end != len(raw):
        raise ProofVerificationError("RLP contains trailing bytes")
    return value


def _hex_bytes(value: Any, label: str, *, exact_length: int = 0) -> bytes:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise ProofVerificationError("{} must be 0x-prefixed hex".format(label))
    body = value[2:]
    if len(body) % 2:
        raise ProofVerificationError("{} has odd-length hex".format(label))
    try:
        raw = bytes.fromhex(body)
    except ValueError as exc:
        raise ProofVerificationError("{} is malformed hex".format(label)) from exc
    if exact_length and len(raw) != exact_length:
        raise ProofVerificationError(
            "{} must be {} bytes".format(label, exact_length)
        )
    return raw


def _nibbles(raw: bytes) -> Tuple[int, ...]:
    return tuple(part for byte in raw for part in (byte >> 4, byte & 0x0F))


def _compact_path(raw: bytes) -> Tuple[bool, Tuple[int, ...]]:
    if not raw:
        raise ProofVerificationError("trie compact path is empty")
    nibbles = _nibbles(raw)
    flag = nibbles[0]
    if flag > 3:
        raise ProofVerificationError("trie compact path flag is invalid")
    leaf = bool(flag & 2)
    odd = bool(flag & 1)
    if odd:
        path = nibbles[1:]
    else:
        if len(nibbles) < 2 or nibbles[1] != 0:
            raise ProofVerificationError("trie compact path padding is invalid")
        path = nibbles[2:]
    return leaf, tuple(path)


def _verify_trie_proof(
    root_hash: bytes,
    key: bytes,
    proof_nodes: Sequence[bytes],
    *,
    allow_absence: bool,
) -> Optional[bytes]:
    """Return a proven RLP value, or ``None`` for a canonical absence proof."""

    if len(root_hash) != 32:
        raise ProofVerificationError("trie root must be 32 bytes")
    if not proof_nodes:
        raise ProofVerificationError("trie proof is empty")
    expected_reference = root_hash
    path = _nibbles(key)
    cursor = 0
    proof_index = 0
    while True:
        if len(expected_reference) < 32:
            encoded = expected_reference
        else:
            if proof_index >= len(proof_nodes):
                raise ProofVerificationError("trie proof ended before a value was proven")
            encoded = proof_nodes[proof_index]
            proof_index += 1
            if not isinstance(encoded, bytes) or not encoded:
                raise ProofVerificationError("trie proof node is empty")
            if keccak256(encoded) != expected_reference:
                raise ProofVerificationError("trie proof node reference mismatch")
        decoded = decode_rlp(encoded)
        if not isinstance(decoded, list):
            raise ProofVerificationError("trie proof node must be an RLP list")
        if len(decoded) == 17:
            if cursor == len(path):
                value = decoded[16]
                if not isinstance(value, bytes):
                    raise ProofVerificationError("trie branch value is malformed")
                if proof_index != len(proof_nodes):
                    raise ProofVerificationError("trie proof has trailing nodes")
                if not value:
                    if allow_absence:
                        return None
                    raise ProofVerificationError("trie branch has no value")
                return value
            child = decoded[path[cursor]]
            if not isinstance(child, bytes):
                raise ProofVerificationError("trie branch child is malformed")
            if not child:
                if allow_absence and proof_index == len(proof_nodes):
                    return None
                raise ProofVerificationError("trie branch proves absence, not an account")
            expected_reference = child
            cursor += 1
            continue
        if len(decoded) == 2:
            encoded_path, child_or_value = decoded
            if not isinstance(encoded_path, bytes) or not isinstance(child_or_value, bytes):
                raise ProofVerificationError("trie short node fields must be bytes")
            leaf, segment = _compact_path(encoded_path)
            if tuple(path[cursor : cursor + len(segment)]) != segment:
                if allow_absence and proof_index == len(proof_nodes):
                    return None
                raise ProofVerificationError("trie short-node path mismatch")
            cursor += len(segment)
            if leaf:
                if cursor != len(path) or not child_or_value:
                    raise ProofVerificationError("trie leaf does not prove requested account")
                if proof_index != len(proof_nodes):
                    raise ProofVerificationError("trie proof has trailing nodes")
                return child_or_value
            if not child_or_value:
                raise ProofVerificationError("trie extension has no child")
            expected_reference = child_or_value
            continue
        raise ProofVerificationError("trie node must have 2 or 17 fields")


def verify_trie_proof(root_hash: bytes, key: bytes, proof_nodes: Sequence[bytes]) -> bytes:
    """Return the RLP value proven at ``key`` or raise on any ambiguity."""

    value = _verify_trie_proof(
        root_hash, key, proof_nodes, allow_absence=False
    )
    if value is None:  # pragma: no cover - guarded by allow_absence=False
        raise ProofVerificationError("trie proof proves absence")
    return value


def verify_trie_proof_or_absence(
    root_hash: bytes, key: bytes, proof_nodes: Sequence[bytes]
) -> Optional[bytes]:
    """Return a proven value or ``None`` for a cryptographic absence proof."""

    return _verify_trie_proof(
        root_hash, key, proof_nodes, allow_absence=True
    )


def _strict_uint(raw: Rlp, label: str) -> int:
    if not isinstance(raw, bytes):
        raise ProofVerificationError("{} must be RLP bytes".format(label))
    if raw and raw[0] == 0:
        raise ProofVerificationError("{} has non-canonical leading zero".format(label))
    return int.from_bytes(raw, "big") if raw else 0


def verify_account_proof(
    *, state_root: str, address: str, proof_result: Any
) -> VerifiedAccount:
    """Verify an EIP-1186 account proof against a pinned block state root."""

    root = _hex_bytes(state_root, "stateRoot", exact_length=32)
    account_address = _hex_bytes(address, "address", exact_length=20)
    if not isinstance(proof_result, dict):
        raise ProofVerificationError("eth_getProof result must be an object")
    reported_address = str(proof_result.get("address") or "").lower()
    if reported_address != address.lower():
        raise ProofVerificationError("eth_getProof address mismatch")
    nodes_value = proof_result.get("accountProof")
    if not isinstance(nodes_value, list) or not nodes_value:
        raise ProofVerificationError("eth_getProof accountProof is missing")
    nodes = [
        _hex_bytes(value, "accountProof node") for value in nodes_value
    ]
    account_rlp = verify_trie_proof(root, keccak256(account_address), nodes)
    decoded = decode_rlp(account_rlp)
    if not isinstance(decoded, list) or len(decoded) != 4:
        raise ProofVerificationError("Ethereum account RLP must have four fields")
    nonce = _strict_uint(decoded[0], "account nonce")
    balance = _strict_uint(decoded[1], "account balance")
    storage_root_raw = decoded[2]
    code_hash_raw = decoded[3]
    if (
        not isinstance(storage_root_raw, bytes)
        or len(storage_root_raw) != 32
        or not isinstance(code_hash_raw, bytes)
        or len(code_hash_raw) != 32
    ):
        raise ProofVerificationError("account storageRoot/codeHash must be bytes32")
    verified = VerifiedAccount(
        nonce=nonce,
        balance=balance,
        storage_root="0x" + storage_root_raw.hex(),
        code_hash="0x" + code_hash_raw.hex(),
    )
    reported_code_hash = str(proof_result.get("codeHash") or "").lower()
    reported_storage_hash = str(proof_result.get("storageHash") or "").lower()
    try:
        reported_nonce = int(str(proof_result.get("nonce")), 16)
        reported_balance = int(str(proof_result.get("balance")), 16)
    except (TypeError, ValueError) as exc:
        raise ProofVerificationError("eth_getProof account fields are malformed") from exc
    if (
        reported_code_hash != verified.code_hash
        or reported_storage_hash != verified.storage_root
        or reported_nonce != nonce
        or reported_balance != balance
    ):
        raise ProofVerificationError("eth_getProof authored account fields contradict MPT proof")
    return verified


def verify_account_proof_or_absence(
    *, state_root: str, address: str, proof_result: Any
) -> Optional[VerifiedAccount]:
    """Verify an EIP-1186 account or a canonical proof of account absence."""

    root = _hex_bytes(state_root, "stateRoot", exact_length=32)
    account_address = _hex_bytes(address, "address", exact_length=20)
    if not isinstance(proof_result, dict):
        raise ProofVerificationError("eth_getProof result must be an object")
    if str(proof_result.get("address") or "").lower() != address.lower():
        raise ProofVerificationError("eth_getProof address mismatch")
    nodes_value = proof_result.get("accountProof")
    if not isinstance(nodes_value, list) or not nodes_value:
        raise ProofVerificationError("eth_getProof accountProof is missing")
    nodes = [_hex_bytes(value, "accountProof node") for value in nodes_value]
    account_rlp = verify_trie_proof_or_absence(
        root, keccak256(account_address), nodes
    )
    if account_rlp is not None:
        return verify_account_proof(
            state_root=state_root,
            address=address,
            proof_result=proof_result,
        )
    try:
        reported_nonce = int(str(proof_result.get("nonce")), 16)
        reported_balance = int(str(proof_result.get("balance")), 16)
    except (TypeError, ValueError) as exc:
        raise ProofVerificationError("absent account fields are malformed") from exc
    if (
        reported_nonce != 0
        or reported_balance != 0
        or str(proof_result.get("codeHash") or "").lower() != EMPTY_CODE_HASH
        or str(proof_result.get("storageHash") or "").lower()
        != EMPTY_TRIE_ROOT
        or proof_result.get("storageProof") not in ([], None)
    ):
        raise ProofVerificationError(
            "eth_getProof authored fields contradict account absence"
        )
    return None


def _slot_key(value: Any, label: str) -> Tuple[int, bytes]:
    if not isinstance(value, str) or not value.startswith("0x"):
        raise ProofVerificationError("{} must be a hex storage key".format(label))
    try:
        number = int(value, 16)
    except ValueError as exc:
        raise ProofVerificationError("{} is malformed hex".format(label)) from exc
    if number < 0 or number >= 1 << 256:
        raise ProofVerificationError("{} is outside uint256".format(label))
    return number, number.to_bytes(32, "big")


def verify_storage_proofs(
    *,
    state_root: str,
    address: str,
    proof_result: Any,
    expected_slots: Sequence[str],
) -> Mapping[str, int]:
    """Verify exact EIP-1186 storage proofs against the account storage root.

    Zero-valued slots are authenticated with trie absence proofs; a provider's
    authored ``value: 0x0`` is never accepted on its own.
    """

    account = verify_account_proof(
        state_root=state_root, address=address, proof_result=proof_result
    )
    if not isinstance(proof_result, Mapping):
        raise ProofVerificationError("eth_getProof result must be an object")
    storage_proof = proof_result.get("storageProof")
    if not isinstance(storage_proof, list):
        raise ProofVerificationError("eth_getProof storageProof must be an array")

    expected: Dict[int, str] = {}
    for index, slot in enumerate(expected_slots):
        number, _encoded = _slot_key(slot, "expected slot {}".format(index))
        if number in expected:
            raise ProofVerificationError("expected storage slots are duplicated")
        expected[number] = "0x" + number.to_bytes(32, "big").hex()
    if len(storage_proof) != len(expected):
        raise ProofVerificationError("storageProof does not contain the exact slot set")

    root = _hex_bytes(account.storage_root, "storageRoot", exact_length=32)
    verified: Dict[str, int] = {}
    seen = set()
    for index, item in enumerate(storage_proof):
        if not isinstance(item, Mapping) or set(item) != {"key", "value", "proof"}:
            raise ProofVerificationError("storageProof entry fields are invalid")
        number, encoded_slot = _slot_key(item.get("key"), "storageProof key")
        if number not in expected or number in seen:
            raise ProofVerificationError("storageProof key is unexpected or duplicated")
        seen.add(number)
        nodes_value = item.get("proof")
        if not isinstance(nodes_value, list) or not nodes_value:
            raise ProofVerificationError("storageProof nodes are missing")
        nodes = [_hex_bytes(node, "storageProof node") for node in nodes_value]
        encoded_value = verify_trie_proof_or_absence(
            root, keccak256(encoded_slot), nodes
        )
        if encoded_value is None:
            value = 0
        else:
            decoded = decode_rlp(encoded_value)
            value = _strict_uint(decoded, "storage value")
        try:
            reported = int(str(item.get("value")), 16)
        except (TypeError, ValueError) as exc:
            raise ProofVerificationError("storageProof value is malformed") from exc
        if reported != value:
            raise ProofVerificationError(
                "storageProof authored value contradicts trie proof"
            )
        verified[expected[number]] = value
    if seen != set(expected):
        raise ProofVerificationError("storageProof slot set is incomplete")
    return verified
