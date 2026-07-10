from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


SCRIPT_ROOT = Path(__file__).resolve().parent
CONTRACTS = SCRIPT_ROOT.parent
if str(SCRIPT_ROOT / "task18") not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT / "task18"))

from run_dual_lane_simulation import SCRIPT_TARGET, execute  # noqa: E402


class Task18DualLaneSimulationTest(unittest.TestCase):
    def test_explicit_tool_path_executes_both_lanes_without_external_state(self) -> None:
        self.assertEqual(
            SCRIPT_TARGET,
            "task18-tools/SimulateTestnetDualLane.s.sol:SimulateTestnetDualLane",
        )
        self.assertFalse((CONTRACTS / "script/SimulateTestnetDualLane.s.sol").exists())
        self.assertTrue((CONTRACTS / "task18-tools/SimulateTestnetDualLane.s.sol").is_file())
        if shutil.which("forge") is None:
            self.fail("forge is required for the Task-18 lifecycle proof")

        before = set(CONTRACTS.glob(".task18-dual-*"))
        with tempfile.TemporaryDirectory() as temporary:
            receipt_path = Path(temporary) / "dual-lane.json"
            receipt = execute(receipt_path)

            self.assertEqual(
                receipt["status"],
                "PASS_WITH_PRODUCTION_LIFECYCLE_BLOCKED_BY_1_ETH_FLOOR",
            )
            self.assertFalse(receipt["broadcast"])
            self.assertFalse(receipt["rpcUsed"])
            self.assertFalse(receipt["keystoreUsed"])
            self.assertEqual(receipt["laneAStatus"], "BLOCKED_BY_PRODUCTION_MIN_RAISE")
            self.assertEqual(receipt["laneAProductionMinRaiseWei"], 10**18)
            self.assertEqual(receipt["laneAContractCount"], 8)
            self.assertTrue(receipt["laneASetupErased"])
            self.assertEqual(receipt["laneBStatus"], "PASS")
            self.assertEqual(receipt["laneBGenesisWei"], 6 * 10**15)
            self.assertEqual(receipt["laneBContractCount"], 8)
            self.assertEqual(receipt["laneBActionCount"], 37)
            self.assertTrue(receipt["laneBSetupErased"])
            self.assertTrue(receipt["laneBNftPermanentlyLocked"])
            self.assertTrue(receipt["laneBFinalAccountingExact"])

            graph = json.loads(
                Path(str(receipt_path) + ".graph-calldata.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(graph["laneA"]), 24)
            self.assertEqual(len(graph["laneB"]), 24)
            for lane in ("a", "b"):
                core_path = Path(str(receipt_path) + f".lane-{lane}-core.json")
                core = json.loads(core_path.read_text(encoding="utf-8"))
                for attestation in core["buildAttestation"]["contracts"].values():
                    runtime_path = core_path.parent / attestation["runtimeFile"]
                    self.assertTrue(runtime_path.is_file())

        self.assertEqual(set(CONTRACTS.glob(".task18-dual-*")), before)


if __name__ == "__main__":
    unittest.main()
