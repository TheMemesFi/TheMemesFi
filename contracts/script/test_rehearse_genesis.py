from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


CONTRACTS_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = CONTRACTS_ROOT / "script" / "RehearseGenesis.s.sol"
CANONICAL_MANIFEST_SHA256 = "698fb916f39a03f5b7fe4d0e98dd18b7e5e22e490ca9fd853ae3256a6fc0df16"
GENESIS_SUPPLY = 1_000_000_000 * 10**18
LOCKED_BOOTSTRAP_BASE_UNITS = 1_000_000


class RehearseGenesisScriptTest(unittest.TestCase):
    def _sanitized_env(self, out: Path, cache: Path) -> dict[str, str]:
        allowlist = (
            "HOME",
            "LANG",
            "LC_ALL",
            "LOGNAME",
            "PATH",
            "SHELL",
            "SSL_CERT_FILE",
            "TERM",
            "TMPDIR",
            "USER",
        )
        env = {key: os.environ[key] for key in allowlist if key in os.environ}
        env.update(
            {
                "FOUNDRY_PROFILE": "task18_rehearsal",
                "FOUNDRY_OUT": str(out),
                "FOUNDRY_CACHE_PATH": str(cache),
            }
        )
        return env

    def _run_rehearsal(self, *, hostile_manifest_override: bool = False) -> dict[str, object]:
        with tempfile.TemporaryDirectory(dir=CONTRACTS_ROOT) as tmp:
            root = Path(tmp)
            receipt = root / "lifecycle.json"
            out = root / "out"
            cache = root / "cache"
            env = self._sanitized_env(out, cache)
            if hostile_manifest_override:
                hostile = root / "hostile-manifest.json"
                hostile.write_text('{"manifestType":"attacker-controlled"}\n')
                env["TASK10_BYTECODE_MANIFEST"] = str(hostile)

            completed = subprocess.run(
                [
                    "forge",
                    "script",
                    "script/RehearseGenesis.s.sol:RehearseGenesis",
                    "--force",
                    "--sig",
                    "dryRunAndWrite(string)",
                    str(receipt),
                    "-vv",
                ],
                cwd=CONTRACTS_ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=600,
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stdout)
            evidence = json.loads(receipt.read_text())

        self.assertFalse(root.exists(), "temporary receipt, output and cache must be removed")
        return evidence

    def _assert_deployment_identity(self, evidence: dict[str, object]) -> None:
        source = evidence["source"]
        self.assertEqual(source["bytecodeManifestSha256"], CANONICAL_MANIFEST_SHA256)
        self.assertEqual(source["compilerIdentity"], "0.8.26+commit.8a97fa7a")
        for field in (
            "compilerInputSha256",
            "compilerOutputSha256",
            "projectSourcesSha256",
            "inputSourcesSha256",
            "dependencySourcesSha256",
            "dependenciesLockSha256",
            "foundryTomlSha256",
        ):
            self.assertRegex(source[field], r"^[0-9a-f]{64}$")

        deployment = evidence["deployment"]
        self.assertRegex(deployment["graphHash"], r"^0x[0-9a-f]{64}$")
        self.assertNotEqual(deployment["graphHash"], "0x" + "0" * 64)
        self.assertEqual(deployment["contractCount"], 8)
        self.assertEqual(deployment["libraryCount"], 3)
        self.assertTrue(deployment["setupErased"])

        nodes = [deployment["deploymentFactory"]]
        nodes.extend(deployment["libraries"].values())
        nodes.extend(deployment["contracts"].values())
        self.assertEqual(len(nodes), 12)
        addresses: set[str] = set()
        for node in nodes:
            self.assertRegex(node["address"], r"^0x[0-9a-fA-F]{40}$")
            self.assertRegex(node["runtimeCodehash"], r"^0x[0-9a-f]{64}$")
            self.assertNotEqual(node["runtimeCodehash"], "0x" + "0" * 64)
            addresses.add(node["address"].lower())
        self.assertEqual(len(addresses), len(nodes))

    def _assert_lifecycle_accounting(self, evidence: dict[str, object]) -> None:
        self.assertEqual(evidence["routes"]["v2Count"], 2)
        self.assertEqual(evidence["routes"]["v3Count"], 3)
        self.assertGreater(evidence["routes"]["v2StartTimestamp"], 0)
        self.assertGreaterEqual(
            evidence["routes"]["v2EndTimestamp"], evidence["routes"]["v2StartTimestamp"] + 1_800
        )
        self.assertEqual(evidence["routes"]["observedEnd"], evidence["routes"]["v2EndTimestamp"])

        lifecycle = evidence["lifecycle"]
        self.assertEqual(lifecycle["finalState"], "Finalized")
        self.assertEqual(lifecycle["trancheCount"], 10)
        self.assertEqual(lifecycle["uniqueDepositorCount"], 2)
        self.assertEqual(lifecycle["depositTransactionCount"], 3)
        self.assertEqual(lifecycle["withdrawalTransactionCount"], 1)
        self.assertEqual(lifecycle["netCommitted"], 10**18)

        supply = evidence["supply"]
        self.assertEqual(supply["genesisSupply"], GENESIS_SUPPLY)
        self.assertEqual(supply["lockedBootstrapBaseUnits"], LOCKED_BOOTSTRAP_BASE_UNITS)
        self.assertGreater(supply["seedMint"], 0)
        self.assertEqual(supply["finalLaunchSupply"], supply["genesisSupply"] + supply["seedMint"])
        self.assertGreaterEqual(supply["lockedMetfAtLaunch"], supply["lockedBootstrapBaseUnits"])
        self.assertGreater(supply["lpMetfAtLaunch"], 0)
        self.assertEqual(supply["liquidFounderMetfAtLaunch"], 0)
        self.assertEqual(supply["seedEscrowMetfAtLaunch"], 0)
        self.assertEqual(supply["poolManagerMetfAtLaunch"], supply["lpMetfAtLaunch"])
        self.assertEqual(
            supply["genesisEscrowMetfAtLaunch"]
            + supply["lockedMetfAtLaunch"]
            + supply["poolManagerMetfAtLaunch"],
            supply["finalLaunchSupply"],
        )
        self.assertEqual(
            supply["seedMint"],
            supply["lpMetfAtLaunch"]
            + supply["lockedMetfAtLaunch"]
            - supply["lockedBootstrapBaseUnits"],
        )
        self.assertGreater(supply["directRedeemShares"], 0)
        self.assertEqual(
            supply["supplyAfterParticipantPaths"],
            supply["finalLaunchSupply"] - supply["directRedeemShares"],
        )

        accounting = evidence["accounting"]
        self.assertEqual(accounting["participantAStartEth"], 2 * 10**18)
        self.assertEqual(accounting["participantAWithdrawalReceived"], 10**17)
        self.assertEqual(accounting["participantAEthAfterDepositCycle"], 15 * 10**17)
        self.assertEqual(accounting["genesisTrackedEthAfterDeposits"], 10**18)
        self.assertEqual(accounting["genesisActualEthAfterDeposits"], 10**18)
        self.assertEqual(accounting["genesisTrackedEthFinal"], 0)
        self.assertEqual(accounting["genesisActualEthFinal"], 0)
        self.assertEqual(accounting["zapEthFinal"], 0)
        self.assertEqual(accounting["zapWethFinal"], 0)
        self.assertEqual(accounting["seedActualEthFinal"], accounting["seedTrackedEthFinal"])
        for field in (
            "vaultAccounted",
            "vaultActual",
            "vaultDeferred",
            "zapTokenResiduals",
            "genesisTokenResiduals",
            "seedTokenResiduals",
        ):
            self.assertEqual(len(accounting[field]), 5)
        self.assertEqual(accounting["vaultAccounted"], accounting["vaultActual"])
        self.assertTrue(all(value == 0 for value in accounting["vaultDeferred"]))
        self.assertTrue(all(value == 0 for value in accounting["zapTokenResiduals"]))
        self.assertTrue(all(value == 0 for value in accounting["genesisTokenResiduals"]))
        self.assertTrue(all(value == 0 for value in accounting["seedTokenResiduals"]))

        fees = evidence["fees"]
        self.assertEqual(
            fees["expectedTotal"], fees["genesis"] + fees["zapBuy"] + fees["zapSell"]
        )
        self.assertEqual(fees["collectorCounter"], fees["expectedTotal"])
        self.assertEqual(fees["collectorRecordedUnflushed"], fees["expectedTotal"])
        self.assertEqual(fees["collectorBalance"], fees["expectedTotal"])

    def test_complete_local_lifecycle_writes_a_content_bound_non_broadcast_receipt(self) -> None:
        evidence = self._run_rehearsal()

        self.assertEqual(evidence["receiptType"], "metf.phase0.local-lifecycle-rehearsal")
        self.assertEqual(evidence["schemaVersion"], 2)
        self.assertEqual(evidence["chainId"], 46630)
        self.assertEqual(evidence["status"], "PASS")
        self.assertFalse(evidence["broadcast"])
        self.assertEqual(evidence["infrastructureLabel"], "controlled-testnet-only")
        self._assert_deployment_identity(evidence)
        self._assert_lifecycle_accounting(evidence)

        self.assertTrue(evidence["liquidity"]["nftPermanentlyLocked"])
        self.assertGreater(evidence["liquidity"]["tokenId"], 0)
        self.assertGreater(evidence["liquidity"]["liquidity"], 0)
        self.assertGreater(evidence["participant"]["claimedMetf"], 0)
        self.assertGreater(evidence["participant"]["zapBuyShares"], 0)
        self.assertGreater(evidence["participant"]["zapSellEth"], 0)
        self.assertEqual(len(evidence["participant"]["inKindPaid"]), 5)
        self.assertTrue(all(amount > 0 for amount in evidence["participant"]["inKindPaid"]))
        self.assertTrue(evidence["invariants"]["feeCountedOnce"])
        self.assertTrue(evidence["invariants"]["vaultAccountingExact"])

    def test_hostile_inherited_manifest_override_cannot_redirect_rehearsal(self) -> None:
        evidence = self._run_rehearsal(hostile_manifest_override=True)
        self.assertEqual(evidence["status"], "PASS")
        self._assert_deployment_identity(evidence)

    def test_source_has_no_broadcast_rpc_secret_or_storage_shortcuts(self) -> None:
        source = SCRIPT_PATH.read_text()
        for forbidden in (
            "vm.startBroadcast",
            "vm.broadcast",
            "vm.rpc",
            "vm.ffi",
            "vm.etch",
            "vm.store",
            "vm.load",
            "vm.envAddress",
            "vm.envUint",
            "PRIVATE_KEY",
            "MNEMONIC",
            "SEED_PHRASE",
        ):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
