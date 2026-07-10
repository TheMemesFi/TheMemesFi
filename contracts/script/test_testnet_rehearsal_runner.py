from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

SCRIPT_ROOT = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from json_schema import validate_json_schema
from task18.generate_low_raise_harness import OUTPUT as LOW_RAISE_HARNESS_SOURCE
from task18.generate_low_raise_harness import render as render_low_raise_harness
from testnet_rehearsal_runner import (
    BROADCAST_CONFIRMATION,
    CANONICAL_EXPLORER,
    CANONICAL_RPC,
    DEDICATED_DEPLOYER,
    EXACT_PRODUCTION_CONTRACT_KEYS,
    HARNESS_BASKET_BUDGET_WEI,
    HARNESS_GENESIS_CAPITAL_WEI,
    HARNESS_LEG_WEI,
    HARNESS_MIN_EXECUTABLE_TRANCHE_WEI,
    HARNESS_RESERVED_FEE_WEI,
    HARNESS_TRANCHE_WEI,
    ONE_FAUCET_CLAIM_WEI,
    TARGET_EXECUTION_CEILING_WEI,
    BroadcastBlocked,
    PreflightError,
    _create_address,
    _is_deployment_action,
    build_plan,
    build_testnet_harness_source,
    inspect_keystore,
    validate_broadcast_authorization,
    validate_plan,
)


ZERO_HASH = "0x" + "0" * 64
CODE = "0x60006000"
SCHEMA = SCRIPT_ROOT / "testnet-rehearsal-plan.schema.json"


class FakeReadOnlyTransport:
    def __init__(
        self,
        *,
        chain_id: int = 46630,
        balance: int = 0,
        nonce: int = 7,
        gas_price: int = 10_000_000,
    ) -> None:
        self.chain_id = chain_id
        self.balance = balance
        self.nonce = nonce
        self.gas_price = gas_price
        self.rpc_calls: list[tuple[str, list[object]]] = []
        self.http_calls: list[str] = []

    def rpc(self, method: str, params: list[object]) -> object:
        self.rpc_calls.append((method, params))
        if method == "eth_chainId":
            return hex(self.chain_id)
        if method == "eth_getBalance":
            return hex(self.balance)
        if method == "eth_getTransactionCount":
            return hex(self.nonce)
        if method == "eth_gasPrice":
            return hex(self.gas_price)
        if method == "eth_getBlockByNumber":
            return {
                "number": hex(89_245_640),
                "hash": "0x" + "ab" * 32,
                "baseFeePerGas": hex(self.gas_price),
                "timestamp": hex(1_800_000_000),
            }
        if method == "eth_getCode":
            return CODE
        if method == "eth_call":
            call = params[0]
            selector = call["data"]
            if selector == "0xdc4c90d3":
                return "0x" + "0" * 24 + "8366a39cc670b4001a1121b8f6a443a643e40951"
            if selector == "0x12261ee7":
                return "0x" + "0" * 24 + "000000000022d473030f116ddee9f6b43ac78ba3"
        raise AssertionError(f"unexpected RPC call: {method} {params}")

    def get_json(self, url: str) -> object:
        self.http_calls.append(url)
        if url.endswith("api?module=block&action=eth_block_number"):
            return {"jsonrpc": "2.0", "result": hex(89_245_639), "id": 1}
        if url.endswith("api/v2/smart-contracts/verification/config"):
            return {
                "is_rust_verifier_microservice_enabled": True,
                "license_types": {"mit": 3},
            }
        raise AssertionError(f"unexpected HTTP call: {url}")


def _write_keystore(path: Path, address: str = DEDICATED_DEPLOYER) -> None:
    path.write_text(
        json.dumps(
            {
                "version": 3,
                "address": address.removeprefix("0x").lower(),
                "crypto": {
                    "cipher": "aes-128-ctr",
                    "ciphertext": "11" * 32,
                    "cipherparams": {"iv": "22" * 16},
                    "kdf": "scrypt",
                    "kdfparams": {"dklen": 32, "n": 2, "p": 1, "r": 8, "salt": "33" * 32},
                    "mac": "44" * 32,
                },
                "id": "00000000-0000-0000-0000-000000000000",
            }
        )
    )
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


class TestnetRehearsalRunnerTest(unittest.TestCase):
    def test_keystore_must_be_encrypted_mode_600_and_bound_to_dedicated_address(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wallet.json"
            _write_keystore(path)
            binding = inspect_keystore(path, DEDICATED_DEPLOYER)
            self.assertEqual(binding.address, DEDICATED_DEPLOYER.lower())
            self.assertEqual(binding.kind, "encrypted-web3-v3")

            path.chmod(0o644)
            with self.assertRaisesRegex(PreflightError, "0600"):
                inspect_keystore(path, DEDICATED_DEPLOYER)

            _write_keystore(path, "0x" + "12" * 20)
            with self.assertRaisesRegex(PreflightError, "dedicated deployer"):
                inspect_keystore(path, DEDICATED_DEPLOYER)

            path.unlink()
            path.write_text("0x" + "11" * 32)
            path.chmod(0o600)
            with self.assertRaisesRegex(PreflightError, "strict JSON|encrypted Web3 keystore"):
                inspect_keystore(path, DEDICATED_DEPLOYER)

    def test_harness_is_a_mechanically_relocated_copy_with_one_semantic_change(self) -> None:
        generated, identity = build_testnet_harness_source()
        production = (REPO_ROOT / "contracts/src/GenesisEscrow.sol").read_text()
        self.assertEqual(generated, render_low_raise_harness(production))
        self.assertEqual(generated, LOW_RAISE_HARNESS_SOURCE.read_text())
        self.assertEqual(identity["semanticDeltaCount"], 1)
        self.assertEqual(identity["productionContract"], "GenesisEscrow")
        self.assertEqual(identity["harnessContract"], "GenesisEscrowLowRaiseHarness")
        self.assertRegex(identity["sourceSha256"], r"^[0-9a-f]{64}$")

    def test_read_only_preflight_builds_dual_lane_plan_for_one_faucet_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keystore = Path(tmp) / "wallet.json"
            _write_keystore(keystore)
            transport = FakeReadOnlyTransport(balance=0)

            plan = build_plan(
                transport=transport,
                rpc_url=CANONICAL_RPC,
                explorer_url=CANONICAL_EXPLORER,
                deployer=DEDICATED_DEPLOYER,
                keystore=keystore,
            )

        validate_plan(plan)
        validate_json_schema(plan, SCHEMA)
        self.assertEqual(plan["receiptType"], "metf.phase0.testnet-rehearsal-plan")
        self.assertEqual(plan["chainId"], 46630)
        self.assertEqual(plan["deployer"], DEDICATED_DEPLOYER.lower())
        self.assertEqual(plan["mode"], "dry-run-no-broadcast")
        self.assertEqual(plan["status"], "BLOCKED_FUNDS_AND_SIMULATION")
        self.assertFalse(plan["broadcastAuthorized"])
        self.assertEqual(plan["preflight"]["balanceWei"], 0)
        self.assertTrue(plan["preflight"]["poolManager"]["available"])
        self.assertTrue(plan["preflight"]["positionManager"]["available"])
        self.assertTrue(plan["preflight"]["explorerApi"])
        self.assertTrue(plan["preflight"]["sourceVerifier"])

        budget = plan["budget"]
        self.assertEqual(budget["harnessGenesisCapitalWei"], HARNESS_GENESIS_CAPITAL_WEI)
        self.assertEqual(budget["harnessFounderSeedWei"], 6)
        self.assertEqual(budget["zapBuyFundingSource"], "recycled-genesis-fee")
        self.assertEqual(budget["externalProtocolCapitalWei"], HARNESS_GENESIS_CAPITAL_WEI + 6 + 500)
        self.assertEqual(budget["gasUnitsEvidence"], 47_124_297)
        self.assertEqual(budget["gasUnitsUpperBound"], 100_000_000)
        self.assertEqual(budget["maxGasWei"], 2_500_000_000_000_000)
        self.assertEqual(budget["executionUpperBoundWei"], 8_500_000_000_000_506)
        self.assertLessEqual(budget["executionUpperBoundWei"], TARGET_EXECUTION_CEILING_WEI)
        self.assertEqual(budget["recommendedFaucetWei"], ONE_FAUCET_CLAIM_WEI)
        self.assertTrue(budget["oneFaucetClaimEnough"])
        self.assertEqual(
            budget["reserveAfterExecutionUpperBoundWei"],
            ONE_FAUCET_CLAIM_WEI - budget["executionUpperBoundWei"],
        )

        economics = plan["lanes"]["testnetHarness"]["economics"]
        self.assertEqual(economics["minExecutableTrancheWei"], HARNESS_MIN_EXECUTABLE_TRANCHE_WEI)
        self.assertEqual(economics["derivedMinRaiseWei"], HARNESS_GENESIS_CAPITAL_WEI)
        self.assertEqual(economics["reservedFeeWei"], HARNESS_RESERVED_FEE_WEI)
        self.assertEqual(economics["basketBudgetWei"], HARNESS_BASKET_BUDGET_WEI)
        self.assertEqual(economics["trancheCount"], 10)
        self.assertEqual(economics["trancheWei"], HARNESS_TRANCHE_WEI)
        self.assertEqual(economics["legWei"], HARNESS_LEG_WEI)
        self.assertTrue(economics["allTenTranchesNonzero"])
        self.assertTrue(economics["allDivisibilityChecksPass"])

        production_lane = plan["lanes"]["exactProduction"]
        self.assertEqual(production_lane["label"], "exact-production-bytecode")
        self.assertEqual(production_lane["minRaiseWei"], 10**18)
        self.assertTrue(production_lane["lifecycleCapitalBlocked"])
        self.assertFalse(production_lane["lifecycleExecuted"])
        self.assertEqual(set(production_lane["contracts"]), set(EXACT_PRODUCTION_CONTRACT_KEYS))
        self.assertTrue(all(node["address"] is None for node in production_lane["contracts"].values()))

        harness_lane = plan["lanes"]["testnetHarness"]
        self.assertEqual(harness_lane["label"], "testnet-harness-only")
        self.assertFalse(harness_lane["productionEquivalent"])
        self.assertEqual(harness_lane["semanticDelta"]["semanticDeltaCount"], 1)
        self.assertFalse(harness_lane["lifecycleCapitalBlocked"])

        self.assertEqual(len(plan["transactions"]), 114)
        self.assertEqual(len(plan["lifecycleSteps"]), 37)
        self.assertEqual(plan["transactions"][0]["sequence"], 1)
        self.assertEqual(plan["transactions"][-1]["sequence"], 114)
        self.assertEqual(sum(1 for row in plan["transactions"] if row["phase"] == "exact-production-graph"), 24)
        self.assertEqual(sum(1 for row in plan["transactions"] if row["phase"] == "testnet-harness-only"), 24)
        self.assertEqual(sum(1 for row in plan["transactions"] if row["phase"] == "harness-lifecycle"), 37)
        for row in plan["transactions"]:
            self.assertIn("expectedAddress", row)
            self.assertIn("expectedRuntimeCodehash", row)
            self.assertIn("callTarget", row)
            self.assertIn("calldataKeccak", row)
            self.assertIn("simulationStatus", row)
        self.assertGreaterEqual(len(plan["sourceVerificationCommands"]), 16)
        lock_verification = next(
            item
            for item in plan["sourceVerificationCommands"]
            if item["lane"] == "exact-production-graph" and item["contract"] == "LiquidityLock"
        )
        self.assertIsNone(lock_verification["address"])

        serialized = json.dumps(plan).lower()
        for forbidden in ("keystore", "ciphertext", "private key", "password", "mnemonic", "secret"):
            self.assertNotIn(forbidden, serialized)

        allowed_rpc = {
            "eth_chainId",
            "eth_getBalance",
            "eth_getTransactionCount",
            "eth_gasPrice",
            "eth_getBlockByNumber",
            "eth_getCode",
            "eth_call",
        }
        self.assertTrue({method for method, _ in transport.rpc_calls} <= allowed_rpc)
        self.assertFalse(any(method.startswith("eth_send") for method, _ in transport.rpc_calls))

    def test_mainnet_is_hard_rejected_even_for_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keystore = Path(tmp) / "wallet.json"
            _write_keystore(keystore)
            with self.assertRaisesRegex(PreflightError, "Mainnet 4663 is forbidden"):
                build_plan(
                    transport=FakeReadOnlyTransport(chain_id=4663),
                    rpc_url=CANONICAL_RPC,
                    explorer_url=CANONICAL_EXPLORER,
                    deployer=DEDICATED_DEPLOYER,
                    keystore=keystore,
                )

    def test_high_live_gas_is_emitted_as_a_hard_budget_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keystore = Path(tmp) / "wallet.json"
            _write_keystore(keystore)
            plan = build_plan(
                transport=FakeReadOnlyTransport(
                    balance=ONE_FAUCET_CLAIM_WEI, gas_price=50_000_000
                ),
                rpc_url=CANONICAL_RPC,
                explorer_url=CANONICAL_EXPLORER,
                deployer=DEDICATED_DEPLOYER,
                keystore=keystore,
            )
        validate_plan(plan)
        validate_json_schema(plan, SCHEMA)
        self.assertEqual(plan["status"], "BLOCKED_GAS_BUDGET")
        self.assertFalse(plan["budget"]["withinNineMillietherTarget"])
        self.assertFalse(plan["budget"]["oneFaucetClaimEnough"])

    def test_runner_contains_no_remote_sender_or_broadcast_primitive(self) -> None:
        source = (SCRIPT_ROOT / "testnet_rehearsal_runner.py").read_text().lower()
        for forbidden in (
            "eth_sendrawtransaction",
            "eth_sendtransaction",
            "cast send",
            "startbroadcast",
            "vm.broadcast",
        ):
            self.assertNotIn(forbidden, source)

    def test_broadcast_authorization_requires_every_gate_and_executor_remains_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keystore = Path(tmp) / "wallet.json"
            _write_keystore(keystore)
            funded = FakeReadOnlyTransport(balance=ONE_FAUCET_CLAIM_WEI)
            unsigned_plan = build_plan(
                transport=funded,
                rpc_url=CANONICAL_RPC,
                explorer_url=CANONICAL_EXPLORER,
                deployer=DEDICATED_DEPLOYER,
                keystore=keystore,
            )
            simulation_rows = []
            for row in unsigned_plan["transactions"]:
                is_deploy = _is_deployment_action(row["action"])
                expected_address = row["expectedAddress"]
                if is_deploy and expected_address is None:
                    expected_address = "0x" + f"{row['sequence'] + 1000:040x}"
                simulation_rows.append(
                    {
                        "sequence": row["sequence"],
                        "action": row["action"],
                        "sender": row["sender"],
                        "nonce": row["nonce"],
                        "valueWei": row["valueWei"],
                        "callTarget": None if row["action"].endswith("deploy:deploymentFactory") or row["phase"] == "controlled-testnet-only" and row["action"].startswith("deploy:") else "0x" + "ab" * 20,
                        "calldataKeccak": "0x" + f"{row['sequence'] + 500:064x}",
                        "status": "PASS",
                        "gasUsed": 100_000 + row["sequence"],
                        "expectedAddress": expected_address,
                        "expectedRuntimeCodehash": "0x" + f"{row['sequence']:064x}" if is_deploy else None,
                    }
                )
            by_action = {row["action"]: row for row in simulation_rows}

            def contract_nodes(prefix: str, genesis_action: str) -> dict[str, dict[str, str]]:
                action_by_key = {
                    "metf": f"{prefix}:deploy:metf",
                    "basketVault": f"{prefix}:deploy:basketVault",
                    "zapRouter": f"{prefix}:deploy:zapRouter",
                    "feeCollector": f"{prefix}:deploy:feeCollector",
                    "feeHook": f"{prefix}:deploy:feeHook",
                    "genesisEscrow": genesis_action,
                    "liquiditySeedEscrow": f"{prefix}:deploy:liquiditySeedEscrow",
                }
                nodes = {
                    key: {
                        "address": by_action[action]["expectedAddress"],
                        "runtimeCodehash": by_action[action]["expectedRuntimeCodehash"],
                    }
                    for key, action in action_by_key.items()
                }
                seed = nodes["liquiditySeedEscrow"]["address"]
                nodes["liquidityLock"] = {
                    "address": _create_address(seed, 1),
                    "runtimeCodehash": "0x" + "fe" * 32,
                }
                return nodes

            evidence = {
                "receiptType": "metf.phase0.testnet-local-simulation",
                "chainId": 46630,
                "deployer": DEDICATED_DEPLOYER,
                "startingNonce": unsigned_plan["preflight"]["pendingNonce"],
                "transactions": simulation_rows,
                "lanes": {
                    "exactProduction": {
                        "contracts": contract_nodes("laneA", "laneA:deploy:genesisEscrow"),
                        "setupErasureStatus": "PASS",
                        "lifecycleCapitalBlocked": True,
                    },
                    "testnetHarness": {
                        "contracts": contract_nodes(
                            "laneB", "laneB:deploy:testnetGenesisEscrowHarness"
                        ),
                        "setupErasureStatus": "PASS",
                        "lifecycleStatus": "PASS",
                        "lifecycleSteps": unsigned_plan["lifecycleSteps"],
                        "economics": unsigned_plan["lanes"]["testnetHarness"]["economics"],
                    },
                },
            }
            plan = build_plan(
                transport=FakeReadOnlyTransport(balance=ONE_FAUCET_CLAIM_WEI),
                rpc_url=CANONICAL_RPC,
                explorer_url=CANONICAL_EXPLORER,
                deployer=DEDICATED_DEPLOYER,
                keystore=keystore,
                simulation_evidence=evidence,
            )

            with self.assertRaises(BroadcastBlocked):
                validate_broadcast_authorization(
                    plan=plan,
                    broadcast=False,
                    confirmation=BROADCAST_CONFIRMATION,
                    keystore=keystore,
                )
            with self.assertRaisesRegex(BroadcastBlocked, "confirmation phrase"):
                validate_broadcast_authorization(
                    plan=plan,
                    broadcast=True,
                    confirmation="wrong",
                    keystore=keystore,
                )

            authorization = validate_broadcast_authorization(
                plan=plan,
                broadcast=True,
                confirmation=BROADCAST_CONFIRMATION,
                keystore=keystore,
            )

        self.assertEqual(authorization["chainId"], 46630)
        self.assertEqual(authorization["deployer"], DEDICATED_DEPLOYER.lower())
        self.assertEqual(authorization["signingMode"], "interactive-local-keystore-only")
        self.assertFalse(authorization["executorInstalled"])
        self.assertTrue(plan["simulationEvidenceComplete"])
        self.assertEqual(
            plan["lanes"]["exactProduction"]["contracts"]["liquidityLock"]["address"],
            evidence["lanes"]["exactProduction"]["contracts"]["liquidityLock"]["address"],
        )


if __name__ == "__main__":
    unittest.main()
