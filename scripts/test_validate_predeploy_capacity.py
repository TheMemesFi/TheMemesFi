#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from validate_predeploy_capacity import (
    PredeployValidationError,
    validate_predeploy_envelope,
    validate_receipt_freshness,
)
from json_schema import JsonSchemaError, validate_json_schema


HASH = "0x" + "ab" * 32
SHA = "cd" * 32


def reference(name: str) -> dict[str, str]:
    return {"file": "release/evidence/{}.json".format(name), "sha256": SHA}


def request() -> dict:
    roles = {
        key: "0x" + ("{:02x}".format(index + 1) * 20)
        for index, key in enumerate(("guardian", "feeRecipient", "opener", "keeper", "capacitySigner", "founder"))
    }
    return {
        "requestType": "metf.phase0.predeploy-operational-reserve-request",
        "schemaVersion": 1,
        "chainId": 4663,
        "snapshot": {
            "blockNumber": 123,
            "blockHash": HASH,
            "timestamp": 1_800_000_000,
            "finality": {
                "tag": "finalized",
                "blockNumber": 123,
                "blockHash": HASH,
            },
        },
        "expiresAt": "1800003600",
        "policyIdentity": {
            "schemaVersion": 1,
            "policyType": "metf.phase0.capacity-policy",
            "sha256": SHA,
        },
        "deploymentPlanIdentity": {
            "gitCommit": "12" * 20,
            "graphHash": HASH,
            "routeHash": HASH,
            "seedConfigHash": HASH,
            "requiredFounderNotionalWei": "1",
            "deploymentSigner": roles["founder"],
            "deploymentNonce": "0",
            "roles": roles,
            "hasV2Routes": True,
        },
        "sourceReplayIdentity": {
            "attestationSha256": SHA,
            "compilerInputSha256": SHA,
            "compilerOutputSha256": SHA,
        },
        "toolchain": {
            "foundryVersion": "1.7.1",
            "foundryCommit": "4072e48705af9d93e3c0f6e29e93b5e9a40caed8",
            "solcIdentity": "0.8.26+commit.8a97fa7a",
            "evmVersion": "cancun",
            "optimizer": {"enabled": True, "runs": 200},
            "viaIR": False,
        },
        "references": {
            "capacityPolicy": reference("policy"),
            "deploymentPlan": reference("target"),
            "shadowDeploymentPlan": reference("shadow"),
            "deploymentBuildInfo": reference("build"),
            "founderGasEvidence": reference("gas"),
        },
    }


class PredeployCapacityValidationTest(unittest.TestCase):
    def test_request_envelope_requires_exact_schema_chain_finality_expiry_and_bindings(self) -> None:
        validate_predeploy_envelope(request())
        mutations = []
        for key in (
            "requestType",
            "schemaVersion",
            "expiresAt",
            "policyIdentity",
            "deploymentPlanIdentity",
            "sourceReplayIdentity",
            "toolchain",
        ):
            value = request()
            value.pop(key)
            mutations.append(value)
        wrong_chain = request()
        wrong_chain["chainId"] = 46630
        mutations.append(wrong_chain)
        nonfinal = request()
        nonfinal["snapshot"]["finality"]["tag"] = "latest"
        mutations.append(nonfinal)
        mismatched_finality = request()
        mismatched_finality["snapshot"]["finality"]["blockHash"] = "0x" + "ef" * 32
        mutations.append(mismatched_finality)
        missing_shadow = request()
        missing_shadow["references"].pop("shadowDeploymentPlan")
        mutations.append(missing_shadow)
        wrong_expiry = request()
        wrong_expiry["expiresAt"] = "1800003599"
        mutations.append(wrong_expiry)
        for mutation in mutations:
            with self.subTest(keys=sorted(mutation)), self.assertRaises(PredeployValidationError):
                validate_predeploy_envelope(mutation)

    def test_receipt_freshness_rejects_future_expired_and_nonfinal_snapshots(self) -> None:
        receipt = {
            "chainId": 4663,
            "snapshot": request()["snapshot"],
            "expiresAt": "1800003600",
            "policy": {"receiptFreshnessSeconds": 3600},
        }
        validate_receipt_freshness(receipt, now=1_800_000_001)
        with self.assertRaisesRegex(PredeployValidationError, "expired"):
            validate_receipt_freshness(receipt, now=1_800_003_601)
        future = json.loads(json.dumps(receipt))
        future["snapshot"]["timestamp"] = 1_800_000_100
        future["expiresAt"] = "1800003700"
        with self.assertRaisesRegex(PredeployValidationError, "future"):
            validate_receipt_freshness(future, now=1_800_000_001)
        nonfinal = json.loads(json.dumps(receipt))
        nonfinal["snapshot"]["finality"]["tag"] = "latest"
        with self.assertRaisesRegex(PredeployValidationError, "finalized"):
            validate_receipt_freshness(nonfinal, now=1_800_000_001)

    def test_request_schema_is_closed_and_requires_all_content_addressed_evidence(self) -> None:
        schema_path = Path(__file__).resolve().parents[1] / "scanner" / "schema" / "predeploy-operational-reserve-request.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            set(schema["properties"]["references"]["required"]),
            {
                "capacityPolicy",
                "deploymentPlan",
                "shadowDeploymentPlan",
                "deploymentBuildInfo",
                "founderGasEvidence",
            },
        )
        validate_json_schema(request(), schema_path)
        extra = request()
        extra["untrustedOverride"] = True
        with self.assertRaisesRegex(JsonSchemaError, "extra keys"):
            validate_json_schema(extra, schema_path)


if __name__ == "__main__":
    unittest.main()
