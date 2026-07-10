from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scanner.metf.source_rebuild import (
    RebuildResult,
    SourceRebuildError,
    detect_alternate_token_authorities,
    rebuild_foreign_source,
    strict_json,
    verify_owner_guarded_token_semantics,
    verify_permanent_lp_locker_semantics,
    verify_safe_130_movable_semantics,
)


class ForeignSourceRebuildTest(unittest.TestCase):
    @staticmethod
    def _safe_result(contract: str) -> RebuildResult:
        storage = []
        abi = ()
        if contract == "SafeL2":
            storage = [
                {"label": "singleton", "slot": "0", "offset": 0, "type": "t_address"},
                {
                    "label": "owners",
                    "slot": "2",
                    "offset": 0,
                    "type": "t_mapping(t_address,t_address)",
                },
                {"label": "ownerCount", "slot": "3", "offset": 0, "type": "t_uint256"},
                {"label": "threshold", "slot": "4", "offset": 0, "type": "t_uint256"},
            ]
            abi = (
                {
                    "type": "function",
                    "name": "execTransaction",
                    "inputs": [
                        {"type": value}
                        for value in (
                            "address",
                            "uint256",
                            "bytes",
                            "uint8",
                            "uint256",
                            "uint256",
                            "uint256",
                            "address",
                            "address",
                            "bytes",
                        )
                    ],
                },
            )
        return RebuildResult(
            target_path="contracts/{}.sol".format(contract),
            target_contract=contract,
            runtime_matches=True,
            exact_runtime_matches=True,
            compiler_sha256="a6a8f9f9388c5fcd9222474e00270242c832e936b0f5257c20374d27ee5bd1ab",
            standard_input_sha256="c79dc68e8e8cdd50a359a4ddfae685c15e96546357902e307ae07fbf8fd55ad0",
            compiler_output_sha256="ab324e26d4d4075720da874af6fc1ea73323327e8da00ea4dccf16daf0965465",
            immutable_spans=(),
            immutable_values={},
            abi=abi,
            storage_layout={"storage": storage},
            asts={},
        )

    def _payload(self) -> bytes:
        return json.dumps(
            {
                "is_fully_verified": True,
                "is_partially_verified": False,
                "compiler_version": "v0.8.24+commit.e11b9ed9",
                "file_path": "src/LpLocker.sol",
                "name": "LpLocker",
                "source_code": "contract LpLocker {}",
                "additional_sources": [],
                "compiler_settings": {"optimizer": {"enabled": True, "runs": 200}},
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()

    def _compiler_output(self, *, dangerous: bool = False) -> dict:
        nodes = [
            {
                "id": index,
                "nodeType": "VariableDeclaration",
                "stateVariable": True,
                "mutability": "immutable" if name != "tokenId" else "mutable",
                "name": name,
            }
            for index, name in enumerate(
                ("positionManager", "feeRecipient", "tokenId"), start=1
            )
        ]
        nodes.append(
            {
                "nodeType": "MemberAccess",
                "memberName": "transferFrom" if dangerous else "collect",
            }
        )
        return {
            "contracts": {
                "src/LpLocker.sol": {
                    "LpLocker": {
                        "abi": [
                            {
                                "type": "function",
                                "name": "collectFees",
                                "stateMutability": "nonpayable",
                            },
                            {
                                "type": "function",
                                "name": "onERC721Received",
                                "stateMutability": "nonpayable",
                            },
                            {
                                "type": "function",
                                "name": "tokenId",
                                "stateMutability": "view",
                            },
                        ],
                        "evm": {
                            "deployedBytecode": {
                                "object": "60000000",
                                "linkReferences": {},
                                "immutableReferences": {
                                    "1": [{"start": 1, "length": 1}],
                                    "2": [{"start": 2, "length": 1}]
                                },
                            }
                        },
                        "storageLayout": {"storage": []},
                    }
                }
            },
            "sources": {"src/LpLocker.sol": {"ast": {"nodes": nodes}}},
        }

    def _fake_compiler(self, root: Path, output: dict) -> Path:
        compiler = root / "solc"
        payload = json.dumps(output, sort_keys=True, separators=(",", ":"))
        compiler.write_text(
            "#!/bin/sh\nread ignored\nprintf '%s' '" + payload + "'\n"
        )
        compiler.chmod(0o755)
        return compiler

    def _token_output(self, *, guarded: bool) -> dict:
        abi = [
            {"type": "function", "name": name, "stateMutability": "nonpayable"}
            for name in ("approve", "transfer", "transferFrom", "setTax")
        ]
        modifier = (
            [{"modifierName": {"name": "onlyOwner"}}] if guarded else []
        )
        return {
            "contracts": {
                "src/LpLocker.sol": {
                    "LpLocker": {
                        "abi": abi,
                        "evm": {
                            "deployedBytecode": {
                                "object": "6000",
                                "linkReferences": {},
                                "immutableReferences": {},
                            }
                        },
                        "storageLayout": {
                            "storage": [
                                {"label": "_owner", "slot": "9", "offset": 0}
                            ]
                        },
                    }
                }
            },
            "sources": {
                "src/LpLocker.sol": {
                    "ast": {
                        "nodes": [
                            {
                                "nodeType": "FunctionDefinition",
                                "implemented": True,
                                "visibility": "external",
                                "name": "setTax",
                                "modifiers": modifier,
                            }
                        ]
                    }
                }
            },
        }

    def test_runtime_is_rebuilt_with_only_declared_immutables_masked(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            compiler = self._fake_compiler(Path(temp), self._compiler_output())
            digest = hashlib.sha256(compiler.read_bytes()).hexdigest()
            result = rebuild_foreign_source(
                explorer_payload_raw=self._payload(),
                live_runtime_hex="0x60ffaa00",
                compiler=compiler,
                expected_compiler_sha256=digest,
            )
        self.assertTrue(result.runtime_matches)
        self.assertFalse(result.exact_runtime_matches)
        self.assertEqual(result.immutable_spans, ((1, 1), (2, 1)))
        self.assertTrue(
            verify_permanent_lp_locker_semantics(
                result,
                expected_immutables={
                    "positionManager": "0xff",
                    "feeRecipient": "0xaa",
                },
            )
        )

    def test_unmasked_runtime_or_dangerous_locker_operation_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            compiler = self._fake_compiler(
                Path(temp), self._compiler_output(dangerous=True)
            )
            digest = hashlib.sha256(compiler.read_bytes()).hexdigest()
            result = rebuild_foreign_source(
                explorer_payload_raw=self._payload(),
                live_runtime_hex="0x61ffaa00",
                compiler=compiler,
                expected_compiler_sha256=digest,
            )
        self.assertFalse(result.runtime_matches)
        self.assertFalse(
            verify_permanent_lp_locker_semantics(
                result,
                expected_immutables={
                    "positionManager": "0xff",
                    "feeRecipient": "0xaa",
                },
            )
        )

    def test_builtin_selfdestruct_and_new_expression_are_forbidden(self) -> None:
        for dangerous_node in (
            {
                "nodeType": "FunctionCall",
                "expression": {"nodeType": "Identifier", "name": "selfdestruct"},
            },
            {"nodeType": "NewExpression"},
        ):
            with self.subTest(node=dangerous_node["nodeType"]):
                output = self._compiler_output()
                output["sources"]["src/LpLocker.sol"]["ast"]["nodes"].append(
                    dangerous_node
                )
                with tempfile.TemporaryDirectory() as temp:
                    compiler = self._fake_compiler(Path(temp), output)
                    digest = hashlib.sha256(compiler.read_bytes()).hexdigest()
                    result = rebuild_foreign_source(
                        explorer_payload_raw=self._payload(),
                        live_runtime_hex="0x60ffaa00",
                        compiler=compiler,
                        expected_compiler_sha256=digest,
                    )
                self.assertFalse(
                    verify_permanent_lp_locker_semantics(
                        result,
                        expected_immutables={
                            "positionManager": "0xff",
                            "feeRecipient": "0xaa",
                        },
                    )
                )

    def test_duplicate_source_metadata_keys_are_rejected(self) -> None:
        with self.assertRaisesRegex(SourceRebuildError, "duplicate"):
            strict_json(b'{"name":"a","name":"b"}', "source")

    def test_owner_guarded_profile_derives_exact_owner_slot(self) -> None:
        for guarded in (True, False):
            with self.subTest(guarded=guarded), tempfile.TemporaryDirectory() as temp:
                compiler = self._fake_compiler(
                    Path(temp), self._token_output(guarded=guarded)
                )
                digest = hashlib.sha256(compiler.read_bytes()).hexdigest()
                result = rebuild_foreign_source(
                    explorer_payload_raw=self._payload(),
                    live_runtime_hex="0x6000",
                    compiler=compiler,
                    expected_compiler_sha256=digest,
                )
                profile = verify_owner_guarded_token_semantics(result)
                if guarded:
                    self.assertIsNotNone(profile)
                    self.assertEqual(profile.owner_slot, "0x" + "00" * 31 + "09")
                else:
                    self.assertIsNone(profile)

    def test_alternate_tax_wallet_authority_is_never_mistaken_for_renounced_owner(self) -> None:
        output = self._token_output(guarded=False)
        contract = output["contracts"]["src/LpLocker.sol"]["LpLocker"]
        contract["storageLayout"]["storage"].append(
            {"label": "taxWallet", "slot": "10", "offset": 0, "type": "t_address"}
        )
        function = output["sources"]["src/LpLocker.sol"]["ast"]["nodes"][0]
        function["modifiers"] = [
            {"modifierName": {"name": "onlyOwnerOrTaxWallet"}}
        ]
        with tempfile.TemporaryDirectory() as temp:
            compiler = self._fake_compiler(Path(temp), output)
            digest = hashlib.sha256(compiler.read_bytes()).hexdigest()
            result = rebuild_foreign_source(
                explorer_payload_raw=self._payload(),
                live_runtime_hex="0x6000",
                compiler=compiler,
                expected_compiler_sha256=digest,
            )
        profiles = detect_alternate_token_authorities(result)
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].role, "taxWallet")
        self.assertEqual(profiles[0].slot, "0x" + "00" * 31 + "0a")
        self.assertEqual(profiles[0].mutators, ("setTax",))

    def test_safe_classifier_requires_exact_130_bundle_and_movable_state_shape(self) -> None:
        proxy = self._safe_result("SafeProxy")
        singleton = self._safe_result("SafeL2")
        self.assertTrue(verify_safe_130_movable_semantics(proxy, singleton))
        forged = RebuildResult(
            **{
                **singleton.__dict__,
                "compiler_output_sha256": "00" * 32,
            }
        )
        self.assertFalse(verify_safe_130_movable_semantics(proxy, forged))


if __name__ == "__main__":
    unittest.main()
