from __future__ import annotations

import json
from pathlib import Path
import unittest

from scanner.metf.mpt import (
    EMPTY_CODE_HASH,
    EMPTY_TRIE_ROOT,
    ProofVerificationError,
    verify_account_proof,
    verify_account_proof_or_absence,
    verify_storage_proofs,
    verify_trie_proof,
)
from scanner.metf.rpc import keccak256


def rlp(value):
    if isinstance(value, int):
        if value == 0:
            value = b""
        else:
            value = value.to_bytes((value.bit_length() + 7) // 8, "big")
    if isinstance(value, bytes):
        if len(value) == 1 and value[0] <= 0x7F:
            return value
        if len(value) < 56:
            return bytes((0x80 + len(value),)) + value
        length = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
        return bytes((0xB7 + len(length),)) + length + value
    payload = b"".join(rlp(item) for item in value)
    if len(payload) < 56:
        return bytes((0xC0 + len(payload),)) + payload
    length = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
    return bytes((0xF7 + len(length),)) + length + payload


def account_fixture():
    address = "0x" + "12" * 20
    storage_root = bytes.fromhex("34" * 32)
    code_hash = bytes.fromhex("56" * 32)
    account = rlp([7, 123_456, storage_root, code_hash])
    key = keccak256(bytes.fromhex(address[2:]))
    # Account keys are 64 nibbles, so the leaf compact path uses the even-leaf
    # flag/padding byte 0x20 followed by the entire key.
    leaf = rlp([b"\x20" + key, account])
    proof = {
        "address": address,
        "accountProof": ["0x" + leaf.hex()],
        "balance": hex(123_456),
        "codeHash": "0x" + code_hash.hex(),
        "nonce": hex(7),
        "storageHash": "0x" + storage_root.hex(),
        "storageProof": [],
    }
    return address, "0x" + keccak256(leaf).hex(), proof


class AccountProofTest(unittest.TestCase):
    def test_pinned_robinhood_cashcat_proof_at_task11_block(self) -> None:
        fixture = json.loads(
            (
                Path(__file__).parent
                / "fixtures"
                / "robinhood-4663-block-5782662-cashcat-proof.json"
            ).read_text()
        )
        self.assertEqual(fixture["chainId"], 4663)
        self.assertEqual(int(fixture["block"]["number"], 16), 5_782_662)
        self.assertEqual(
            fixture["block"]["hash"],
            "0xefb5235a3755699a919912888cf1541461fe131079ccdbc722e9bb5ac3cbdf52",
        )
        account = verify_account_proof(
            state_root=fixture["block"]["stateRoot"],
            address=fixture["accountProof"]["address"],
            proof_result=fixture["accountProof"],
        )
        self.assertEqual(
            account.code_hash,
            "0x725781ccca82a0bf9b1f8920b2fe58ea1e4facf46d0db9f50226d6409de890fe",
        )

    def test_verifies_account_fields_from_state_root(self) -> None:
        address, root, proof = account_fixture()
        account = verify_account_proof(
            state_root=root, address=address, proof_result=proof
        )
        self.assertEqual(account.nonce, 7)
        self.assertEqual(account.balance, 123_456)
        self.assertEqual(account.code_hash, "0x" + "56" * 32)

    def test_rejects_forged_reported_codehash_or_root(self) -> None:
        address, root, proof = account_fixture()
        forged = dict(proof, codeHash="0x" + "99" * 32)
        with self.assertRaises(ProofVerificationError):
            verify_account_proof(state_root=root, address=address, proof_result=forged)
        with self.assertRaises(ProofVerificationError):
            verify_account_proof(
                state_root="0x" + "aa" * 32,
                address=address,
                proof_result=proof,
            )

    def test_rejects_trailing_or_duplicate_proof_nodes(self) -> None:
        address, root, proof = account_fixture()
        forged = dict(proof, accountProof=proof["accountProof"] * 2)
        with self.assertRaises(ProofVerificationError):
            verify_account_proof(state_root=root, address=address, proof_result=forged)

    def test_traverses_embedded_child_without_authored_extra_node(self) -> None:
        # key nibbles are [1, 0]. The root branch selects nibble 1 and embeds a
        # short leaf for the remaining nibble directly (<32-byte RLP).
        leaf = rlp([b"\x30", b"proven"])
        self.assertLess(len(leaf), 32)
        branch = [b""] * 17
        branch[1] = leaf
        encoded_branch = rlp(branch)
        value = verify_trie_proof(
            keccak256(encoded_branch), b"\x10", [encoded_branch]
        )
        self.assertEqual(value, b"proven")

    def test_absence_proof_is_not_accepted_as_an_account(self) -> None:
        branch = [b""] * 17
        encoded_branch = rlp(branch)
        with self.assertRaisesRegex(ProofVerificationError, "absence"):
            verify_trie_proof(
                keccak256(encoded_branch), b"\x10", [encoded_branch]
            )

    def test_absent_holder_account_is_cryptographically_classified_empty_code(self) -> None:
        address = "0x" + "12" * 20
        branch = rlp([b""] * 17)
        proof = {
            "address": address,
            "accountProof": ["0x" + branch.hex()],
            "balance": "0x0",
            "codeHash": EMPTY_CODE_HASH,
            "nonce": "0x0",
            "storageHash": EMPTY_TRIE_ROOT,
            "storageProof": [],
        }
        self.assertIsNone(
            verify_account_proof_or_absence(
                state_root="0x" + keccak256(branch).hex(),
                address=address,
                proof_result=proof,
            )
        )
        with self.assertRaises(ProofVerificationError):
            verify_account_proof_or_absence(
                state_root="0x" + keccak256(branch).hex(),
                address=address,
                proof_result=dict(proof, balance="0x1"),
            )

    def test_storage_value_and_zero_absence_are_verified_from_state_root(self) -> None:
        address = "0x" + "12" * 20
        slot = 5
        encoded_slot = slot.to_bytes(32, "big")
        storage_key = keccak256(encoded_slot)
        storage_leaf = rlp([b"\x20" + storage_key, rlp(42)])
        storage_root = keccak256(storage_leaf)
        code_hash = bytes.fromhex("56" * 32)
        account = rlp([0, 0, storage_root, code_hash])
        account_key = keccak256(bytes.fromhex(address[2:]))
        account_leaf = rlp([b"\x20" + account_key, account])
        proof = {
            "address": address,
            "accountProof": ["0x" + account_leaf.hex()],
            "balance": "0x0",
            "codeHash": "0x" + code_hash.hex(),
            "nonce": "0x0",
            "storageHash": "0x" + storage_root.hex(),
            "storageProof": [
                {
                    "key": hex(slot),
                    "value": hex(42),
                    "proof": ["0x" + storage_leaf.hex()],
                }
            ],
        }
        values = verify_storage_proofs(
            state_root="0x" + keccak256(account_leaf).hex(),
            address=address,
            proof_result=proof,
            expected_slots=[hex(slot)],
        )
        self.assertEqual(values["0x" + encoded_slot.hex()], 42)

        empty_branch = rlp([b""] * 17)
        empty_root = keccak256(empty_branch)
        account = rlp([0, 0, empty_root, code_hash])
        account_leaf = rlp([b"\x20" + account_key, account])
        zero_proof = dict(
            proof,
            accountProof=["0x" + account_leaf.hex()],
            storageHash="0x" + empty_root.hex(),
            storageProof=[
                {
                    "key": hex(slot),
                    "value": "0x0",
                    "proof": ["0x" + empty_branch.hex()],
                }
            ],
        )
        values = verify_storage_proofs(
            state_root="0x" + keccak256(account_leaf).hex(),
            address=address,
            proof_result=zero_proof,
            expected_slots=[hex(slot)],
        )
        self.assertEqual(values["0x" + encoded_slot.hex()], 0)

    def test_storage_proof_rejects_forged_value_or_duplicate_slot(self) -> None:
        address, root, proof = account_fixture()
        proof = dict(proof, storageProof=[])
        with self.assertRaises(ProofVerificationError):
            verify_storage_proofs(
                state_root=root,
                address=address,
                proof_result=proof,
                expected_slots=["0x0"],
            )
        with self.assertRaisesRegex(ProofVerificationError, "duplicated"):
            verify_storage_proofs(
                state_root=root,
                address=address,
                proof_result=proof,
                expected_slots=["0x0", "0x00"],
            )


if __name__ == "__main__":
    unittest.main()
