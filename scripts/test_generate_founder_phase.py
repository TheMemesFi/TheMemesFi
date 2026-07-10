#!/usr/bin/env python3

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from generate_founder_phase import _phase_rows, finalize
from validate_founder_phase import phase_authorization_digest, phase_plan_digest


class FounderPhaseGeneratorTest(unittest.TestCase):
    def test_documented_direct_cli_starts_without_pythonpath(self):
        root = Path(__file__).resolve().parent.parent
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        result = subprocess.run(
            ["python3", str(root / "scripts" / "generate_founder_phase.py"), "--help"],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("{prepare,finalize}", result.stdout)

    def test_open_generator_replaces_budget_placeholder_with_fresh_capacity_signature(self):
        roles = {
            "deployer": "0x" + "1" * 40,
            "founder": "0x" + "2" * 40,
            "opener": "0x" + "3" * 40,
            "keeper": "0x" + "4" * 40,
            "capacitySigner": "0x" + "5" * 40,
        }
        contracts = {
            "genesisEscrow": "0x" + "6" * 40,
            "liquiditySeedEscrow": "0x" + "7" * 40,
            "zapRouter": "0x" + "8" * 40,
        }
        receipt_data = {
            "chainId": "4663",
            "genesis": contracts["genesisEscrow"],
            "routesHash": "0x" + "9" * 64,
            "seedConfigHash": "0x" + "a" * 64,
            "snapshotBlock": "10",
            "snapshotTimestamp": "1800000000",
            "cap": "1000000",
            "founderNotional": "2000000",
            "expiresAt": "1800003600",
            "nonce": "1",
        }
        gas_rows = [{"sequence": index} for index in range(1, 51)]
        gas_rows[24] = {
            "sequence": 25,
            "to": contracts["liquiditySeedEscrow"],
            "valueWei": receipt_data["founderNotional"],
            "calldata": "0xb60d4288",
        }
        gas_rows[25] = {
            "sequence": 26,
            "to": contracts["genesisEscrow"],
            "valueWei": "0",
            "calldata": "0x1234",
        }
        signature = "0x" + "1" * 130
        rows, authorization, tranche = _phase_rows(
            phase="OPEN",
            phase_instance="OPEN",
            execution_mode="NORMAL",
            roles=roles,
            relayer=None,
            contracts=contracts,
            capacity={"receiptData": receipt_data, "eip712Digest": "0x" + "b" * 64},
            capacity_signature=signature,
            gas_rows=gas_rows,
            state_receipt={"stateCalls": []},
            rpc_call=lambda _method, _params: None,
            block_tag="0xa",
            resume_runtime=None,
        )
        self.assertEqual([row["id"] for row in rows], ["L01", "L02"])
        self.assertNotEqual(rows[1]["data"], "0x1234")
        self.assertEqual(authorization["signature"], signature)
        self.assertIsNone(tranche)

    def test_finalize_inserts_only_public_signature_then_runs_full_validator(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            signature_file = root / "signature.txt"
            signature_file.write_text("0x" + "1" * 130 + "\n", encoding="utf-8")
            plan = {
                "phase": "SEED",
                "phaseInstance": "SEED",
                "expiresAt": "2026-07-10T01:00:00Z",
                "planDigest": "0x" + "0" * 64,
                "authorization": {
                    "signedAt": "2026-07-10T00:00:00Z",
                    "signer": "0x" + "2" * 40,
                    "signatureType": "EIP-191",
                    "digest": "0x" + "0" * 64,
                },
            }
            plan["planDigest"] = phase_plan_digest(plan)
            plan["authorization"]["digest"] = phase_authorization_digest(plan)
            request = {
                "requestType": "metf.phase0.founder-phase-signing-request",
                "schemaVersion": 1,
                "status": "AWAITING_FOUNDER_SIGNATURE",
                "authorizationDigest": plan["authorization"]["digest"],
                "plan": plan,
            }
            request_path = root / "request.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            output = root / "plan.json"
            args = SimpleNamespace(
                request=request_path,
                signature_file=signature_file,
                founder_input=root / "founder.json",
                deployment_intent_receipt=root / "intent.json",
                deployment_receipt=root / "deployment.json",
                release_manifest=root / "release.json",
                repo_root=root,
                evidence_root=root / "evidence",
                output=output,
            )
            with patch("generate_founder_phase.validate_founder_phase_plan") as validator:
                result = finalize(args)
            validator.assert_called_once()
            self.assertEqual(result["authorization"]["signature"], "0x" + "1" * 130)
            self.assertEqual(json.loads(output.read_text())["authorization"]["signature"], "0x" + "1" * 130)


if __name__ == "__main__":
    unittest.main()
