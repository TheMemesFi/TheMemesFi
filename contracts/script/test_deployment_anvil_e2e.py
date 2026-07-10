from __future__ import annotations

from copy import deepcopy
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from anvil_deployment_rehearsal import (
    LocalAnvilDeployment,
    validate_local_execution_artifact,
)

from deployment_receipt import (
    BYTECODE_CONTRACTS,
    LOCAL_REHEARSAL_STATUS,
    ReceiptError,
    _keccak,
    attest,
    capture_finalization_archive,
    finalize_receipt,
    validate_schema_file,
)


REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "contracts"
PINNED_BLOCK = 5_782_662
UPSTREAM_RPC = "https://rpc.mainnet.chain.robinhood.com"

ENVIRONMENT = {
    "DEPLOYMENT_CONTROLLER": "0xf5F2AEDf6C7f68a7Bc1907C2203857F2dEC4a887",
    "DEPLOYMENT_NONCE": "0",
    "GUARDIAN": "0xABe60bB8029a4987B817da17e8Ee0B4161C36047",
    "FEE_RECIPIENT": "0x2cf5029A273E7619f5F0c67f5C125bFd27e62295",
    "GENESIS_OPENER": "0x82785455c880D32C36b0C213Af5dC819b094F4cE",
    "GENESIS_KEEPER": "0x130731A2512422bD197E1624A6016DA8a1bBfd52",
    "CAPACITY_SIGNER": "0x466871e7D0ebe7C9EabFe5f2e7f477E7D7F291F5",
    "FOUNDER": "0xD91396EB1Be885d0523eeDe58e3573cf856262E4",
    "MIN_EXECUTABLE_TRANCHE": "10000000000000000",
    "MAX_RAISE": "10000000000000000000",
    "SEED_BASKET_ETH": "1000000000000000000",
    "LP_NATIVE_BUDGET": "1000000000000000000",
}

class DeploymentAnvilEndToEndTest(unittest.TestCase):
    def test_exact_24_transaction_rehearsal_capture_finalize_and_live_verify(self) -> None:
        if os.environ.get("RUN_TASK10_ANVIL_E2E") != "true":
            self.skipTest("set RUN_TASK10_ANVIL_E2E=true for the pinned Robinhood fork rehearsal")

        generated: list[Path] = []
        try:
            build = subprocess.run(
                ["forge", "build", "--build-info"],
                cwd=CONTRACTS,
                env={**os.environ, "FOUNDRY_PROFILE": "task10_runtime"},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(build.returncode, 0, build.stdout)
            build_infos = sorted(
                (CONTRACTS / "out-task10-runtime" / "build-info").glob("*.json"),
                key=lambda path: path.stat().st_mtime_ns,
                reverse=True,
            )

            def contains_complete_runtime_graph(path: Path) -> bool:
                try:
                    contracts = json.loads(path.read_text())["output"]["contracts"]
                except (OSError, KeyError, TypeError, json.JSONDecodeError):
                    return False
                return all(
                    source in contracts and contract in contracts[source]
                    for source, contract in BYTECODE_CONTRACTS.values()
                )

            build_info = next((path for path in build_infos if contains_complete_runtime_graph(path)), None)
            self.assertIsNotNone(build_info, "runtime build-info containing the deployment factory is missing")

            suffix = str(os.getpid())
            core = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-core.json"
            preview = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-preview.json"
            execution = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-execution.json"
            forged_core = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-forged-core.json"
            forged_preview = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-forged-preview.json"
            archive = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-archive.json"
            rehearsal = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-rehearsal.json"
            tx_hashes_path = REPO / "deployments" / ".tmp" / f"task10-anvil-{suffix}-transactions.json"
            generated.extend(
                (
                    core,
                    preview,
                    execution,
                    forged_core,
                    forged_preview,
                    archive,
                    rehearsal,
                    tx_hashes_path,
                )
            )

            environment = {**os.environ, **ENVIRONMENT, "FOUNDRY_PROFILE": "task10_deployment"}
            dry_run = subprocess.run(
                [
                    "forge",
                    "script",
                    "script/DeploySystem.s.sol:DeploySystem",
                    "--sig",
                    "dryRunAndWrite(uint256,string)",
                    "4663",
                    f"../deployments/.tmp/{core.name}",
                    "--rpc-url",
                    UPSTREAM_RPC,
                    "--fork-block-number",
                    str(PINNED_BLOCK),
                    "-vv",
                ],
                cwd=CONTRACTS,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(dry_run.returncode, 0, dry_run.stdout)
            assert build_info is not None

            # Regression for the reviewed immutable-forgery P1: alter only a
            # compiler-declared FeeHook immutable and the two authored runtime
            # hashes while leaving constructor/initcode unchanged. Source A
            # must derive the immutable independently and reject the core.
            forged = json.loads(core.read_text())
            build_info_value = json.loads(build_info.read_text())
            for key in BYTECODE_CONTRACTS:
                source_runtime = Path(str(core) + f".{key}.runtime")
                forged_runtime = Path(str(forged_core) + f".{key}.runtime")
                shutil.copyfile(source_runtime, forged_runtime)
                forged["buildAttestation"]["contracts"][key]["runtimeFile"] = (
                    f"../deployments/.tmp/{forged_runtime.name}"
                )
            immutable_references = build_info_value["output"]["contracts"]["src/FeeHook.sol"][
                "FeeHook"
            ]["evm"]["deployedBytecode"]["immutableReferences"]
            first_position = next(iter(immutable_references.values()))[0]
            forged_fee_hook = Path(str(forged_core) + ".feeHook.runtime")
            forged_runtime_bytes = bytearray(forged_fee_hook.read_bytes())
            start = int(first_position["start"])
            length = int(first_position["length"])
            forged_runtime_bytes[start : start + length] = (0xBEEF).to_bytes(length, "big")
            forged_fee_hook.write_bytes(forged_runtime_bytes)
            forged_hash = _keccak(bytes(forged_runtime_bytes))
            forged_entry = forged["buildAttestation"]["contracts"]["feeHook"]
            forged_entry["runtimeFileSha256"] = "0x" + hashlib.sha256(
                forged_runtime_bytes
            ).hexdigest()
            forged_entry["runtimeCodehash"] = forged_hash
            forged["contracts"]["feeHook"]["codehash"] = forged_hash
            forged_core.write_text(json.dumps(forged, sort_keys=True, indent=2) + "\n")
            with self.assertRaisesRegex(ReceiptError, "immutable|runtime"):
                attest(forged_core, build_info, forged_preview, REPO, preview=True)

            attest(core, build_info, preview, REPO, preview=True)
            with LocalAnvilDeployment(
                preview,
                build_info,
                repo_root=REPO,
                output_path=execution,
            ) as session:
                artifact = session.artifact
                self.assertIsInstance(artifact, dict)
                assert artifact is not None
                validate_schema_file(artifact, REPO / "deployments" / "anvil-execution.schema.json")
                self.assertEqual(artifact["trustStatus"], "local-anvil-rehearsal")
                self.assertEqual(artifact["startNonce"] + 24, artifact["finalNonce"])
                self.assertEqual(len(artifact["transactions"]), 24)
                self.assertEqual(len(artifact["setupRecords"]), 2)
                self.assertEqual(
                    [record["method"] for record in artifact["setupRecords"]],
                    ["anvil_impersonateAccount", "anvil_setBalance"],
                )
                self.assertEqual(
                    [record["sequence"] for record in artifact["setupRecords"]], [1, 2]
                )
                for record in artifact["setupRecords"]:
                    self.assertEqual(json.loads(record["requestJson"])["id"], record["sequence"])
                self.assertEqual(len(artifact["rpcRecords"]), 145)
                self.assertEqual(artifact["rpcRecords"][0]["method"], "eth_chainId")
                self.assertEqual(
                    [record["sequence"] for record in artifact["rpcRecords"]],
                    list(range(1, 146)),
                )
                for record in artifact["rpcRecords"]:
                    self.assertEqual(json.loads(record["requestJson"])["id"], record["sequence"])
                    self.assertEqual(
                        hashlib.sha256(record["requestJson"].encode()).hexdigest(),
                        record["requestSha256"],
                    )
                    self.assertEqual(
                        hashlib.sha256(record["responseJson"].encode()).hexdigest(),
                        record["responseSha256"],
                    )
                for index, row in enumerate(artifact["transactions"], 1):
                    self.assertNotIn("gas", row)
                    self.assertEqual(row["sequence"], index)
                    self.assertEqual(row["contractCreation"], index == 1)
                    start = 1 + (index - 1) * 6
                    methods = [record["method"] for record in artifact["rpcRecords"][start : start + 6]]
                    self.assertEqual(
                        methods,
                        [
                            "eth_estimateGas",
                            "eth_sendTransaction",
                            "eth_getTransactionReceipt",
                            "eth_getRawTransactionByHash",
                            "eth_getTransactionByHash",
                            "eth_getBlockByHash",
                        ],
                    )

                forged_action = deepcopy(artifact)
                forged_action["transactions"][0]["action"] = "forged:looks-self-consistent"
                with self.assertRaisesRegex(ReceiptError, "differs from Source A"):
                    validate_local_execution_artifact(
                        forged_action,
                        receipt_path=preview,
                        build_info_path=build_info,
                        repo_root=REPO,
                    )
                duplicate_hash = deepcopy(artifact)
                duplicate_hash["transactions"][1]["txHash"] = duplicate_hash["transactions"][0][
                    "txHash"
                ]
                with self.assertRaisesRegex(ReceiptError, "not unique"):
                    validate_local_execution_artifact(
                        duplicate_hash,
                        receipt_path=preview,
                        build_info_path=build_info,
                        repo_root=REPO,
                    )

                transaction_hashes = [row["txHash"] for row in artifact["transactions"]]
                tx_hashes_path.write_text(
                    json.dumps({"schemaVersion": 1, "transactionHashes": transaction_hashes}) + "\n"
                )
                latest = session.rpc.call("eth_getBlockByNumber", ["latest", False])
                self.assertIsInstance(latest, dict)
                verification_hash = latest["hash"]
                capture_finalization_archive(
                    preview,
                    tx_hashes_path,
                    session.rpc_url,
                    verification_hash,
                    archive,
                    REPO,
                    build_info,
                    local_rehearsal=True,
                )
                finalize_receipt(
                    preview,
                    archive,
                    rehearsal,
                    REPO / "deployments" / "schema.json",
                    REPO,
                    build_info,
                )
                finalized = json.loads(rehearsal.read_text())
                self.assertEqual(finalized["deploymentStatus"], LOCAL_REHEARSAL_STATUS)
                self.assertEqual(len(finalized["transactions"]), 24)
                self.assertEqual(finalized["quoteService"]["status"], "pending-task18")

                live_verify = subprocess.run(
                    [
                        "forge",
                        "script",
                        "script/VerifyDeployment.s.sol:VerifyDeployment",
                        "--sig",
                        "verify(string)",
                        f"../deployments/.tmp/{rehearsal.name}",
                        "--rpc-url",
                        session.rpc_url,
                        "-vv",
                    ],
                    cwd=CONTRACTS,
                    env={**os.environ, "FOUNDRY_PROFILE": "task10_deployment"},
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
                self.assertEqual(live_verify.returncode, 0, live_verify.stdout)
                self.assertIn("Script ran successfully", live_verify.stdout)
                self.assertIn("graphDigest", live_verify.stdout)
        finally:
            for path in generated:
                path.unlink(missing_ok=True)
                for runtime in path.parent.glob(path.name + ".*.runtime"):
                    runtime.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
