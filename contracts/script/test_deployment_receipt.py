from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deployment_receipt import (
    ATTESTATION_KEYS,
    EXPECTED_DEPLOYMENTS,
    FACTORY_DEPLOYMENT_ORDER,
    ReceiptError,
    _archive_digest,
    _canonical_json,
    _create2_address,
    _decimal_string,
    _derive_transaction_plan,
    _fold_deployment_digest,
    _keccak,
    _is_local_rehearsal_rpc,
    _materialize_finalization,
    _normalize_solc_identity,
    _read_json,
    _rlp_create_address,
    _selector,
    _sha,
    _transaction_rows,
    _validate_deployment_derivations,
    _verify_build_info_sources,
    _word_address,
    _word_hash,
    _word_int,
    BYTECODE_CONTRACTS,
    _validate_genesis_policy,
    _validate_seed_domain,
    attest,
    validate_receipt,
    validate_schema_file,
    finalize_receipt,
    verify_source_attestation,
)


class DeploymentReceiptHelperTest(unittest.TestCase):
    def _deployment_fixture(self) -> dict:
        signer = "0x" + "12" * 20
        signer_nonce = 3
        factory = _rlp_create_address(signer, signer_nonce)
        hook_init_hash = _keccak(b"fixture init feeHook")
        hook_salt = "0x" + (5141).to_bytes(32, "big").hex()
        self.assertEqual(
            int(_create2_address(factory, hook_salt, hook_init_hash), 16) & ((1 << 14) - 1), 0x20CC
        )
        addresses = {"deploymentFactory": factory}
        entries = {}
        digest = "0x" + "00" * 32
        for count, key in enumerate(FACTORY_DEPLOYMENT_ORDER, 1):
            kind, salt_label, nonce, kind_number = EXPECTED_DEPLOYMENTS[key]
            salt = (
                hook_salt
                if key == "feeHook"
                else (_keccak(str(salt_label).encode()) if salt_label else "0x" + "00" * 32)
            )
            init_hash = _keccak(f"fixture init {key}".encode())
            target = (
                _rlp_create_address(factory, nonce)
                if kind == "CREATE"
                else _create2_address(factory, salt, init_hash)
            )
            addresses[key] = target
            runtime = bytes((count,))
            entries[key] = {
                "initCodeHash": init_hash,
                "runtimeCodehash": _keccak(runtime),
                "runtimeBytecode": "0x" + runtime.hex(),
                "runtimeCodeLength": len(runtime),
                "links": {},
                "librarySelfReferences": [],
                "deployment": {"kind": kind, "salt": salt, "nonce": nonce},
            }
            digest = _fold_deployment_digest(
                digest, kind_number, count, target, salt, init_hash, nonce
            )
        addresses["liquidityLock"] = _rlp_create_address(addresses["liquiditySeedEscrow"], 1)
        lock_runtime = b"\xff"
        entries["liquidityLock"] = {
            "initCodeHash": _keccak(b"fixture lock init"),
            "runtimeCodehash": _keccak(lock_runtime),
            "runtimeBytecode": "0x" + lock_runtime.hex(),
            "runtimeCodeLength": 1,
            "links": {},
            "librarySelfReferences": [],
            "deployment": {
                "kind": "CREATE_FROM_SEED",
                "salt": "0x" + "00" * 32,
                "nonce": 1,
            },
        }
        factory_runtime = b"\xfe"
        entries["deploymentFactory"] = {
            "initCodeHash": _keccak(b"fixture factory init"),
            "runtimeCodehash": _keccak(factory_runtime),
            "runtimeBytecode": "0x" + factory_runtime.hex(),
            "runtimeCodeLength": 1,
            "links": {},
            "librarySelfReferences": [],
            "deployment": {
                "kind": "EOA_CREATE",
                "salt": "0x" + "00" * 32,
                "nonce": signer_nonce,
            },
        }
        entries["genesisEscrow"]["links"] = {
            "src/libraries/GenesisSystemValidation.sol:GenesisSystemValidation": addresses[
                "genesisSystemValidation"
            ],
            "src/libraries/GenesisVerification.sol:GenesisVerification": addresses[
                "genesisVerification"
            ],
        }
        entries["liquiditySeedEscrow"]["links"] = {
            "src/libraries/LiquiditySeedValidation.sol:LiquiditySeedValidation": addresses[
                "liquiditySeedValidation"
            ]
        }
        for key in ("genesisSystemValidation", "genesisVerification", "liquiditySeedValidation"):
            entries[key]["librarySelfReferences"] = [
                {"start": 1, "length": 20, "address": addresses[key]}
            ]
        bindings = {
            key: {"address": addresses[key], "codehash": entries[key]["runtimeCodehash"]}
            for key in ATTESTATION_KEYS
        }
        return {
            "deploymentFactory": bindings["deploymentFactory"],
            "deploymentIntent": {"signer": signer, "nonce": signer_nonce},
            "libraries": {key: bindings[key] for key in ("genesisSystemValidation", "genesisVerification", "liquiditySeedValidation")},
            "contracts": {key: bindings[key] for key in ("metf", "basketVault", "zapRouter", "feeCollector", "feeHook", "genesisEscrow", "liquiditySeedEscrow", "liquidityLock")},
            "buildAttestation": {"contracts": entries},
            "hookSalt": hook_salt,
            "deploymentCount": 10,
            "deploymentDigest": digest,
        }

    def _source_fixture(self, root: Path) -> tuple[dict, bytes]:
        contracts = root / "contracts"
        sources = {}
        for source_path, _ in BYTECODE_CONTRACTS.values():
            path = contracts / source_path
            path.parent.mkdir(parents=True, exist_ok=True)
            content = f"// bound source {source_path}\n"
            path.write_text(content)
            sources[source_path] = {"content": content}

        dependency = contracts / "lib" / "dep"
        dependency.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=dependency, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=dependency, check=True)
        subprocess.run(["git", "config", "user.name", "test"], cwd=dependency, check=True)
        dependency_source = dependency / "Lib.sol"
        dependency_source.write_text("// locked dependency\n")
        subprocess.run(["git", "add", "Lib.sol"], cwd=dependency, check=True)
        subprocess.run(["git", "commit", "-qm", "fixture"], cwd=dependency, check=True)
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=dependency, check=True, stdout=subprocess.PIPE, text=True
        ).stdout.strip()
        sources["lib/dep/Lib.sol"] = {"content": dependency_source.read_text()}
        lock = json.dumps(
            {
                "version": 1,
                "dependencies": [
                    {
                        "name": "dep",
                        "repository": "https://example.invalid/dep.git",
                        "commit": commit,
                        "localPath": "contracts/lib/dep",
                    }
                ],
            },
            separators=(",", ":"),
        ).encode()
        return {"input": {"sources": sources}}, lock

    def _full_receipt_fixture(self) -> dict:
        receipt = self._deployment_fixture()
        zero_hash = "0x" + "00" * 32
        commit = "ab" * 20
        contracts_tree = "cd" * 20
        source_url = "https://robinhoodchain.blockscout.com/address/"

        def external_address(index: int) -> str:
            return "0x" + (0x900000 + index).to_bytes(20, "big").hex()

        def binding(address: str, label: str) -> dict:
            return {
                "address": address,
                "codehash": _keccak(f"fixture code {label}".encode()),
                "deploymentTx": zero_hash,
                "explorerUrl": source_url + address,
                "sourceVerificationStatus": "pending-task18",
            }

        receipt["deploymentFactory"].update(
            {
                "deploymentTx": zero_hash,
                "explorerUrl": source_url + receipt["deploymentFactory"]["address"],
                "sourceVerificationStatus": "pending-task18",
            }
        )
        for section in ("libraries", "contracts"):
            for key, item in receipt[section].items():
                item.update(
                    {
                        "deploymentTx": zero_hash,
                        "explorerUrl": source_url + item["address"],
                        "sourceVerificationStatus": "pending-task18",
                    }
                )

        source_hash = "11" * 32
        receipt.update(
            {
                "receiptType": "metf.phase0.deployment",
                "schemaVersion": 1,
                "deploymentStatus": "dry-run",
                "chainId": 4663,
                "networkName": "Fixture Chain",
                "gitCommit": commit,
                "sourceManifest": {
                    "gitCommit": commit,
                    "contractsTree": contracts_tree,
                    "dependenciesLockSha256": source_hash,
                    "foundryTomlSha256": "22" * 32,
                    "bytecodeManifestSha256": "33" * 32,
                    "routeCandidateSha256": "44" * 32,
                },
                "compiler": {
                    "version": "0.8.26",
                    "evmVersion": "cancun",
                    "optimizer": {"enabled": True, "runs": 200},
                    "viaIR": False,
                },
                "blockContext": {
                    "kind": "simulation",
                    "number": 100,
                    "hash": _keccak(b"route snapshot"),
                    "timestamp": 1000,
                },
                "routeHash": _keccak(b"route hash"),
                "seedConfigHash": _keccak(b"seed hash"),
                "seedPolicy": {"basketEth": 10, "lpNativeBudget": 7},
                "requiredFounderNotional": 17,
                "genesisPolicy": {
                    "minExecutableTranche": 10**16,
                    "minRaise": 10**18,
                    "maxRaise": 10**19,
                    "perWalletCap": 5 * 10**17,
                },
                "systemCommitment": _keccak(b"system commitment"),
                "graphHash": _keccak(b"graph hash"),
                "quoteService": {
                    "status": "pending-task18",
                    "endpoint": "",
                    "serviceVersion": "",
                    "evidenceSha256": "",
                },
                "explorerBaseUrl": "https://robinhoodchain.blockscout.com",
            }
        )
        receipt["deploymentIntent"].update(
            {
                "predictedFactory": receipt["deploymentFactory"]["address"],
                "factoryInitCodeHash": receipt["buildAttestation"]["contracts"]["deploymentFactory"][
                    "initCodeHash"
                ],
            }
        )

        infrastructure_keys = ("poolManager", "positionManager", "universalRouter", "quoter", "permit2")
        route_infrastructure_keys = ("weth", "v2Router", "v2Factory", "v3Router", "v3Factory")
        receipt["infrastructure"] = {
            key: binding(external_address(index), key) for index, key in enumerate(infrastructure_keys, 1)
        }
        receipt["routeInfrastructure"] = {
            key: binding(external_address(10 + index), key)
            for index, key in enumerate(route_infrastructure_keys, 1)
        }
        state_view = binding(external_address(20), "stateView")
        receipt["routeCandidate"] = {
            "manifestType": "metf.phase0.predeployment-route-candidate",
            "manifestSha256": "0x" + receipt["sourceManifest"]["routeCandidateSha256"],
            "snapshotBlock": 100,
            "snapshotBlockHash": receipt["blockContext"]["hash"],
            "stateView": state_view,
        }
        symbols = ("CASHCAT", "DIH", "ARROW", "MARIAN", "4663")
        receipt["tokens"] = []
        receipt["routes"] = []
        for index, symbol in enumerate(symbols):
            token = external_address(30 + index)
            pool = external_address(40 + index)
            venue = "v2" if index == 2 else "v3"
            receipt["tokens"].append(
                {
                    "index": index,
                    "symbol": symbol,
                    "address": token,
                    "decimals": 18,
                    "totalSupply": 10**24,
                    "tokenCodehash": _keccak(f"token {index}".encode()),
                }
            )
            receipt["routes"].append(
                {
                    "index": index,
                    "token": token,
                    "venue": venue,
                    "router": receipt["routeInfrastructure"][f"{venue}Router"]["address"],
                    "factory": receipt["routeInfrastructure"][f"{venue}Factory"]["address"],
                    "pool": pool,
                    "fee": 0 if venue == "v2" else 10_000,
                    "poolCodehash": _keccak(f"pool {index}".encode()),
                }
            )
        receipt["roles"] = {
            key: external_address(50 + index)
            for index, key in enumerate(("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder"))
        }
        receipt["canonicalPoolKey"] = {
            "currency0": "0x" + "00" * 20,
            "currency1": receipt["contracts"]["metf"]["address"],
            "fee": 3000,
            "tickSpacing": 60,
            "hooks": receipt["contracts"]["feeHook"]["address"],
            "poolId": _keccak(b"pool id"),
        }

        attestation = receipt["buildAttestation"]
        attestation.update(
            {
                "format": "metf.solc-standard-json-replay-v1",
                "status": "reconstructed-final",
                "compilerInputSha256": "55" * 32,
                "compilerOutputSha256": "66" * 32,
                "compilerIdentity": "0.8.26+commit.8a97fa7a",
                "compilerSettings": {
                    "evmVersion": "cancun",
                    "optimizer": {"enabled": True, "runs": 200},
                    "viaIR": False,
                    "metadata": {"appendCBOR": True, "bytecodeHash": "ipfs", "useLiteralContent": False},
                },
                "sourceBinding": {
                    "inputSourcesSha256": "77" * 32,
                    "projectSourcesSha256": "88" * 32,
                    "dependencySourcesSha256": "99" * 32,
                    "dependenciesLockSha256": source_hash,
                    "foundryTomlSha256": "22" * 32,
                    "dependencyCommits": {"fixture": "ef" * 20},
                },
                "bytecodeManifestSha256": "33" * 32,
            }
        )
        for key, entry in attestation["contracts"].items():
            source_path, contract_name = BYTECODE_CONTRACTS[key]
            entry.update(
                {
                    "sourcePath": source_path,
                    "contractName": contract_name,
                    "constructorArgs": "0x",
                    "creationCodeKeccak256": _keccak(f"creation {key}".encode()),
                    "creationLinkReferences": [],
                    "runtimeLinkReferences": [],
                    "immutableReferences": [],
                    "creationCodeLength": 1,
                    "runtimeCodeLength": len(bytes.fromhex(entry["runtimeBytecode"][2:])),
                }
            )
        attestation["contracts"]["deploymentFactory"]["constructorArgs"] = (
            "0x" + "00" * 12 + receipt["deploymentIntent"]["signer"][2:]
        )
        receipt["graphHash"] = "0xc622018bb1adad84ba20a06d62f5c853cd90e1b8b0ae24de8b9313525916ad56"
        receipt["transactions"] = _transaction_rows(receipt)
        validate_receipt(receipt)
        return receipt

    def _rpc_archive_fixture(self, receipt: dict) -> dict:
        plan = _derive_transaction_plan(receipt)
        factory = receipt["deploymentFactory"]["address"]
        signer = receipt["deploymentIntent"]["signer"]
        start_nonce = receipt["deploymentIntent"]["nonce"]
        tx_hashes = [_keccak(f"transaction {sequence}".encode()) for sequence in range(1, 25)]
        final_block_hash = _keccak(b"finalization block")
        verification_block_hash = _keccak(b"verification block")
        records = []

        def add_record(method: str, params: list, result: object) -> None:
            sequence = len(records) + 1
            request_json = _canonical_json(
                {"jsonrpc": "2.0", "id": sequence, "method": method, "params": params}
            ).decode()
            response_json = _canonical_json(
                {"jsonrpc": "2.0", "id": sequence, "result": result}
            ).decode()
            records.append(
                {
                    "sequence": sequence,
                    "method": method,
                    "params": params,
                    "requestJson": request_json,
                    "requestSha256": _sha(request_json.encode()),
                    "responseJson": response_json,
                    "responseSha256": _sha(response_json.encode()),
                }
            )

        def encode_deployment(expected, init_code: bytes) -> bytes:
            padding = bytes((-len(init_code)) % 32)
            if expected.method == "deployCreate":
                return (
                    _selector("deployCreate(bytes,address)")
                    + _word_int(64, "offset")
                    + _word_address(expected.expected_address, "expected")
                    + _word_int(len(init_code), "length")
                    + init_code
                    + padding
                )
            return (
                _selector("deployCreate2(bytes,bytes32,address)")
                + _word_int(96, "offset")
                + _word_hash(expected.salt, "salt", allow_zero=True)
                + _word_address(expected.expected_address, "expected")
                + _word_int(len(init_code), "length")
                + init_code
                + padding
            )

        add_record("eth_chainId", [], "0x1237")
        for sequence, (expected, tx_hash) in enumerate(zip(plan, tx_hashes), 1):
            if sequence == 1:
                tx_input = b"fixture factory init"
                tx_to = None
                contract_address = factory
            elif expected.method in {"deployCreate", "deployCreate2"}:
                tx_input = encode_deployment(expected, f"fixture init {expected.artifact}".encode())
                tx_to = factory
                contract_address = None
            else:
                tx_input = expected.input_bytes
                tx_to = factory
                contract_address = None
            tx_result = {
                "hash": tx_hash,
                "blockHash": final_block_hash,
                "blockNumber": "0xc8",
                "transactionIndex": hex(sequence - 1),
                "from": signer,
                "to": tx_to,
                "input": "0x" + tx_input.hex(),
                "nonce": hex(start_nonce + sequence - 1),
                "value": "0x0",
                "chainId": "0x1237",
            }
            receipt_result = {
                "transactionHash": tx_hash,
                "blockHash": final_block_hash,
                "blockNumber": "0xc8",
                "transactionIndex": hex(sequence - 1),
                "from": signer,
                "to": tx_to,
                "status": "0x1",
                "contractAddress": contract_address,
            }
            add_record("eth_getTransactionByHash", [tx_hash], tx_result)
            add_record("eth_getTransactionReceipt", [tx_hash], receipt_result)
        add_record(
            "eth_getBlockByHash",
            [final_block_hash, False],
            {"hash": final_block_hash, "number": "0xc8", "timestamp": "0x7d0"},
        )
        add_record(
            "eth_getBlockByHash",
            [verification_block_hash, False],
            {"hash": verification_block_hash, "number": "0xc9", "timestamp": "0x7d1"},
        )
        for key in ("deploymentFactory", "genesisSystemValidation", "genesisVerification", "liquiditySeedValidation", "metf", "basketVault", "zapRouter", "feeCollector", "feeHook", "genesisEscrow", "liquiditySeedEscrow", "liquidityLock"):
            if key == "deploymentFactory":
                item = receipt["deploymentFactory"]
            elif key in receipt["libraries"]:
                item = receipt["libraries"][key]
            else:
                item = receipt["contracts"][key]
            runtime = receipt["buildAttestation"]["contracts"][key]["runtimeBytecode"]
            add_record("eth_getCode", [item["address"], "0xc9"], runtime)
        archive = {
            "archiveType": "metf.rpc-finalization-archive",
            "schemaVersion": 1,
            "chainId": 4663,
            "trustStatus": "untrusted-remote-rpc",
            "rpcUrl": "https://rpc.mainnet.chain.robinhood.com",
            "capturedAtUtc": "2026-07-10T12:00:00Z",
            "verificationBlockHash": verification_block_hash,
            "transactionHashes": tx_hashes,
            "records": records,
        }
        archive["archiveSha256"] = _archive_digest(archive)
        return archive

    def test_stdlib_keccak_matches_ethereum_vectors(self) -> None:
        self.assertEqual(
            _keccak(b""),
            "0xc5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
        )
        self.assertEqual(
            _keccak(b"abc"),
            "0x4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45",
        )

    def test_compiler_identity_is_platform_neutral(self) -> None:
        expected = "0.8.26+commit.8a97fa7a"
        self.assertEqual(
            _normalize_solc_identity("Version: 0.8.26+commit.8a97fa7a.Darwin.appleclang"), expected
        )
        self.assertEqual(
            _normalize_solc_identity("solc, Version: 0.8.26+commit.8a97fa7a.Linux.g++"), expected
        )
        with self.assertRaises(ReceiptError):
            _normalize_solc_identity("Version: 0.8.25+commit.b61c2a91.Linux.g++")

    def test_strict_json_rejects_duplicate_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "duplicate.json"
            path.write_text('{"chainId":4663,"chainId":46630}')
            with self.assertRaisesRegex(ReceiptError, "duplicate key"):
                _read_json(path, "fixture")

    def test_strict_json_accepts_normal_object(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "normal.json"
            path.write_text(json.dumps({"chainId": 46630}))
            self.assertEqual(_read_json(path, "fixture"), {"chainId": 46630})

    def test_schema_status_domains_are_fail_closed(self) -> None:
        receipt = self._full_receipt_fixture()
        schema = Path(__file__).resolve().parents[2] / "deployments" / "schema.json"
        validate_schema_file(receipt, schema)

        impossible = deepcopy(receipt)
        impossible["deploymentStatus"] = "finalized"
        with self.assertRaisesRegex(ReceiptError, "schema"):
            validate_schema_file(impossible, schema)

        missing_evidence = deepcopy(receipt)
        missing_evidence["deploymentStatus"] = "local-rehearsal"
        missing_evidence["blockContext"]["kind"] = "finalization"
        with self.assertRaisesRegex(ReceiptError, "schema"):
            validate_schema_file(missing_evidence, schema)

    def test_source_attestation_validation_requires_full_replay_equality(self) -> None:
        receipt = self._full_receipt_fixture()
        expected = deepcopy(receipt["buildAttestation"])
        with tempfile.TemporaryDirectory() as temporary:
            build_info = Path(temporary) / "build-info.json"
            build_info.write_text("{}")
            with patch("deployment_receipt._derive_source_attestation", return_value=expected):
                verify_source_attestation(receipt, build_info, Path(temporary))
                receipt["buildAttestation"]["compilerInputSha256"] = "00" * 32
                with self.assertRaisesRegex(ReceiptError, "fresh Source-A replay"):
                    verify_source_attestation(receipt, build_info, Path(temporary))

    def test_graph_hash_mutation_fails_closed_at_every_pre_evidence_gate(self) -> None:
        receipt = self._full_receipt_fixture()
        receipt["graphHash"] = "0x" + "ab" * 32
        expected_error = "graphHash differs from independently derived system graph"

        with self.subTest("receipt validation"):
            with self.assertRaisesRegex(ReceiptError, expected_error):
                validate_receipt(receipt)
        with self.subTest("transaction plan"):
            with self.assertRaisesRegex(ReceiptError, expected_error):
                _derive_transaction_plan(receipt)
        with self.subTest("Source-A replay"):
            with tempfile.TemporaryDirectory() as temporary:
                build_info = Path(temporary) / "build-info.json"
                build_info.write_text("{}")
                with patch(
                    "deployment_receipt._derive_source_attestation",
                    return_value=deepcopy(receipt["buildAttestation"]),
                ):
                    with self.assertRaisesRegex(ReceiptError, expected_error):
                        verify_source_attestation(receipt, build_info, Path(temporary))

    def test_attest_rejects_graph_hash_before_source_replay_or_output_write(self) -> None:
        receipt = self._full_receipt_fixture()
        rebuilt_attestation = deepcopy(receipt["buildAttestation"])
        receipt["buildAttestation"]["status"] = "core-runtime-captured"
        receipt["graphHash"] = "0x" + "ab" * 32

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            core_path = root / "core.json"
            build_info_path = root / "build-info.json"
            output_path = root / "attested.json"
            core_path.write_text(json.dumps(receipt))
            build_info_path.write_text("{}")
            with patch(
                "deployment_receipt._derive_source_attestation",
                return_value=rebuilt_attestation,
            ) as replay:
                with self.assertRaisesRegex(
                    ReceiptError,
                    "graphHash differs from independently derived system graph",
                ):
                    attest(core_path, build_info_path, output_path, root, preview=True)
                self.assertFalse(output_path.exists())
                replay.assert_not_called()

    def test_loopback_rehearsal_url_is_exact_and_credential_free(self) -> None:
        self.assertTrue(_is_local_rehearsal_rpc("http://127.0.0.1:18545"))
        for url in (
            "https://rpc.mainnet.chain.robinhood.com",
            "http://user:secret@127.0.0.1:18545",
            "http://127.0.0.1:18545/secret",
            "http://secret.localhost:18545",
        ):
            with self.subTest(url=url):
                self.assertFalse(_is_local_rehearsal_rpc(url))

    def test_candidate_decimal_strings_are_canonical(self) -> None:
        self.assertEqual(_decimal_string("10000000000000000", "fixture", 1), 10**16)
        for value in (100, "", "01", "+1", "-1", "1.0"):
            with self.subTest(value=value):
                with self.assertRaises(ReceiptError):
                    _decimal_string(value, "fixture", 1)

    def test_finalization_replays_archived_rpc_transactions_headers_and_runtime_offline(self) -> None:
        source = self._full_receipt_fixture()
        archive = self._rpc_archive_fixture(source)
        finalized = _materialize_finalization(source, archive)
        self.assertEqual(finalized["deploymentStatus"], "untrusted-rpc-archive")
        self.assertEqual(finalized["blockContext"]["kind"], "finalization")
        self.assertGreater(
            finalized["blockContext"]["number"], finalized["routeCandidate"]["snapshotBlock"]
        )
        self.assertEqual(len(finalized["transactions"]), 24)
        self.assertTrue(all(int(row["txHash"], 16) for row in finalized["transactions"]))
        validate_schema_file(finalized, Path(__file__).resolve().parents[2] / "deployments" / "schema.json")

    def test_finalize_command_path_writes_only_after_offline_replay(self) -> None:
        source = self._full_receipt_fixture()
        archive = self._rpc_archive_fixture(source)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipt_path = root / "source-final.json"
            archive_path = root / "rpc-archive.json"
            output_path = root / "final.json"
            receipt_path.write_text(json.dumps(source))
            archive_path.write_text(json.dumps(archive))
            with (
                patch(
                    "deployment_receipt.verify_source_attestation",
                ),
            ):
                finalize_receipt(
                    receipt_path,
                    archive_path,
                    output_path,
                    Path(__file__).resolve().parents[2] / "deployments" / "schema.json",
                    root,
                    root / "build-info.json",
                )
            finalized = json.loads(output_path.read_text())
            self.assertEqual(finalized["deploymentStatus"], "untrusted-rpc-archive")
            self.assertEqual(finalized["transactions"][-1]["action"], "finalize:sealFactory")

    def test_finalization_fails_closed_on_rpc_semantic_tampering(self) -> None:
        source = self._full_receipt_fixture()

        def rewrite_response(archive: dict, method: str, params: list, mutation) -> None:
            for record in archive["records"]:
                if record["method"] == method and record["params"] == params:
                    response = json.loads(record["responseJson"])
                    mutation(response["result"])
                    record["responseJson"] = _canonical_json(response).decode()
                    record["responseSha256"] = _sha(record["responseJson"].encode())
                    archive["archiveSha256"] = _archive_digest(archive)
                    return
            self.fail(f"missing fixture record {method} {params}")

        archive = self._rpc_archive_fixture(source)
        child_hash = archive["transactionHashes"][1]
        rewrite_response(
            archive,
            "eth_getTransactionByHash",
            [child_hash],
            lambda result: result.__setitem__("input", "0x00"),
        )
        with self.assertRaisesRegex(ReceiptError, "calldata selector/length mismatch"):
            _materialize_finalization(source, archive)

        archive = self._rpc_archive_fixture(source)
        seal_hash = archive["transactionHashes"][-1]
        rewrite_response(
            archive,
            "eth_getTransactionReceipt",
            [seal_hash],
            lambda result: result.__setitem__("status", "0x0"),
        )
        with self.assertRaisesRegex(ReceiptError, "not successful"):
            _materialize_finalization(source, archive)

        archive = self._rpc_archive_fixture(source)
        factory = source["deploymentFactory"]["address"]
        rewrite_response(
            archive,
            "eth_getCode",
            [factory, "0xc9"],
            lambda result: None,
        )
        for record in archive["records"]:
            if record["method"] == "eth_getCode" and record["params"] == [factory, "0xc9"]:
                response = json.loads(record["responseJson"])
                response["result"] = "0x01"
                record["responseJson"] = _canonical_json(response).decode()
                record["responseSha256"] = _sha(record["responseJson"].encode())
                archive["archiveSha256"] = _archive_digest(archive)
                break
        with self.assertRaisesRegex(ReceiptError, "archived runtime code differs"):
            _materialize_finalization(source, archive)

        archive = self._rpc_archive_fixture(source)
        final_block_hash = json.loads(
            next(
                record["responseJson"]
                for record in archive["records"]
                if record["method"] == "eth_getTransactionByHash"
            )
        )["result"]["blockHash"]
        for record in archive["records"]:
            if record["method"] not in {
                "eth_getTransactionByHash",
                "eth_getTransactionReceipt",
                "eth_getBlockByHash",
            }:
                continue
            response = json.loads(record["responseJson"])
            result = response["result"]
            if record["method"] != "eth_getBlockByHash" or result.get("hash") == final_block_hash:
                result["blockNumber" if "blockNumber" in result else "number"] = "0x64"
            record["responseJson"] = _canonical_json(response).decode()
            record["responseSha256"] = _sha(record["responseJson"].encode())
        archive["archiveSha256"] = _archive_digest(archive)
        with self.assertRaisesRegex(ReceiptError, "later observation block context"):
            _materialize_finalization(source, archive)

    def test_remote_archive_cannot_claim_finalized_or_serialize_rpc_credentials(self) -> None:
        source = self._full_receipt_fixture()
        archive = self._rpc_archive_fixture(source)
        observed = _materialize_finalization(source, archive)
        self.assertEqual(observed["deploymentStatus"], "untrusted-rpc-archive")
        self.assertEqual(observed["quoteService"]["status"], "pending-task18")
        archive["rpcUrl"] = "https://rpc-key:secret@rpc.mainnet.chain.robinhood.com/?token=secret"
        archive["archiveSha256"] = _archive_digest(archive)
        with self.assertRaisesRegex(ReceiptError, "public Robinhood RPC origin"):
            _materialize_finalization(source, archive)

    def test_seed_domain_requires_exact_budget_sum(self) -> None:
        receipt = {
            "seedConfigHash": "0x" + "11" * 32,
            "seedPolicy": {"basketEth": 10, "lpNativeBudget": 7},
            "requiredFounderNotional": 17,
        }
        _validate_seed_domain(receipt)
        receipt["requiredFounderNotional"] = 16
        with self.assertRaisesRegex(ReceiptError, "must equal both seed budgets"):
            _validate_seed_domain(receipt)

    def test_seed_domain_rejects_noncanonical_policy_shape(self) -> None:
        receipt = {
            "seedConfigHash": "0x" + "22" * 32,
            "seedPolicy": {"basketEth": 10, "lpNativeBudget": 7, "authoredValid": True},
            "requiredFounderNotional": 17,
        }
        with self.assertRaisesRegex(ReceiptError, "must contain exactly"):
            _validate_seed_domain(receipt)

    def test_genesis_policy_rejects_tampered_live_derivative(self) -> None:
        receipt = {
            "genesisPolicy": {
                "minExecutableTranche": 10**16,
                "minRaise": 10**18,
                "maxRaise": 10**19,
                "perWalletCap": 5 * 10**17,
            }
        }
        _validate_genesis_policy(receipt)
        receipt["genesisPolicy"]["perWalletCap"] -= 500
        with self.assertRaisesRegex(ReceiptError, "domain mismatch"):
            _validate_genesis_policy(receipt)

    def test_source_binding_rejects_foreign_or_relabelled_build_info(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            build_info, lock = self._source_fixture(repo)
            binding = _verify_build_info_sources(
                build_info, repo, lock, b"foundry", source_commit=None
            )
            self.assertIn("projectSourcesSha256", binding)

            pristine = deepcopy(build_info)
            build_info["input"]["sources"]["src/METF.sol"]["content"] = "// foreign source\n"
            with self.assertRaisesRegex(ReceiptError, "differs from Source A"):
                _verify_build_info_sources(build_info, repo, lock, b"foundry", source_commit=None)

            build_info = pristine
            build_info["input"]["sources"]["src/Relabelled.sol"] = {
                "content": build_info["input"]["sources"]["src/METF.sol"]["content"]
            }
            with self.assertRaisesRegex(ReceiptError, "workspace source is missing"):
                _verify_build_info_sources(build_info, repo, lock, b"foundry", source_commit=None)

    def test_factory_digest_binds_every_initcode_address_and_deployment_kind(self) -> None:
        receipt = self._deployment_fixture()
        _validate_deployment_derivations(receipt)

        tampered = deepcopy(receipt)
        tampered["buildAttestation"]["contracts"]["metf"]["deployment"]["nonce"] = 7
        with self.assertRaisesRegex(ReceiptError, "deployment domain mismatch"):
            _validate_deployment_derivations(tampered)

        tampered = deepcopy(receipt)
        tampered["deploymentDigest"] = "0x" + "99" * 32
        with self.assertRaisesRegex(ReceiptError, "deployment digest mismatch"):
            _validate_deployment_derivations(tampered)

        tampered = deepcopy(receipt)
        tampered["buildAttestation"]["contracts"]["genesisEscrow"]["links"][
            "src/libraries/GenesisVerification.sol:GenesisVerification"
        ] = "0x" + "ab" * 20
        with self.assertRaisesRegex(ReceiptError, "library links differ"):
            _validate_deployment_derivations(tampered)


if __name__ == "__main__":
    unittest.main()
