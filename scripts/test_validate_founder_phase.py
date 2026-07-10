#!/usr/bin/env python3

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from json_schema import JsonSchemaError, validate_json_schema
from validate_founder_phase import (
    FounderPhaseError,
    _canonical_row_specs,
    calldata_sha256,
    phase_authorization_digest,
    phase_plan_digest,
    validate_founder_phase_plan,
    validate_phase_clock,
    validate_phase_transaction_contract,
    validate_transactions_against_canonical_plan,
)


ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "config" / "founder-phase-plan.schema.json"
TEST_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_FOUNDER = "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266"


def utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


class FounderPhaseValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary.name)
        self.roles = {
            name: "0x{:040x}".format(index)
            for index, name in enumerate(
                (
                    "deployer",
                    "opener",
                    "keeper",
                    "capacitySigner",
                    "guardian",
                    "feeRecipient",
                    "founder",
                ),
                1,
            )
        }
        self.roles["founder"] = TEST_FOUNDER
        self.founder_input = {
            "roles": self.roles,
            "release": {"sourceCommit": "1" * 40},
        }
        self.founder_path = self.repo / "founder-input.json"
        self.deployment_intent_path = self.repo / "deployment-intent.json"
        self.deployment_path = self.repo / "deployment-live.json"
        self.release_path = self.repo / "release.json"
        self.founder_path.write_bytes(canonical(self.founder_input))
        contracts = {
            name: {"address": "0x{:040x}".format(index)}
            for index, name in enumerate(
                ("genesisEscrow", "liquiditySeedEscrow", "zapRouter"), 70
            )
        }
        self.deployment_intent_path.write_bytes(
            canonical({"receipt": "deployment-intent", "contracts": contracts})
        )
        self.deployment_path.write_bytes(
            canonical({"receipt": "deployment-live", "contracts": contracts})
        )
        self.release_path.write_bytes(canonical({"receipt": "release"}))
        self.base = 1_800_000_000
        self.admission_path = self.repo / "admission.json"
        self.capacity_path = self.repo / "capacity.json"
        self.runtime_path = self.repo / "phase-runtime.json"
        self.admission_path.write_bytes(canonical({"receipt": "admission"}))
        self.capacity_path.write_bytes(
            canonical(
                {
                    "receipt": "capacity",
                    "snapshot": {
                        "blockNumber": 1,
                        "blockHash": "0x" + "1" * 64,
                        "timestamp": self.base,
                    },
                }
            )
        )
        self.runtime_path.write_bytes(canonical({"placeholder": True}))
        self.plan = self.build_plan("OPEN", "OPEN", self.base)
        self.runtime_path.write_bytes(canonical(self.runtime_receipt(self.plan)))
        self.plan = self.build_plan("OPEN", "OPEN", self.base)
        self.sign(self.plan)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def evidence(self, timestamp: int) -> list[dict]:
        return [
            {
                "kind": "admissionReceipt",
                "file": self.admission_path.relative_to(self.repo).as_posix(),
                "sha256": hashlib.sha256(self.admission_path.read_bytes()).hexdigest(),
                "observedAt": utc(timestamp),
                "expiresAt": utc(timestamp + 3_600),
            },
            {
                "kind": "capacityReceipt",
                "file": self.capacity_path.relative_to(self.repo).as_posix(),
                "sha256": hashlib.sha256(self.capacity_path.read_bytes()).hexdigest(),
                "observedAt": utc(timestamp),
                "expiresAt": utc(timestamp + 3_600),
            },
            {
                "kind": "phaseRuntime",
                "file": self.runtime_path.relative_to(self.repo).as_posix(),
                "sha256": hashlib.sha256(self.runtime_path.read_bytes()).hexdigest(),
                "observedAt": utc(timestamp),
                "expiresAt": utc(timestamp + 3_600),
            },
        ]

    def transaction(
        self,
        tx_id: str,
        sequence: int,
        role: str,
        nonce: int,
        evidence_hashes: list[str],
        *,
        value: str = "0",
        target_index: int = 90,
        data: str = "0x1234",
    ) -> dict:
        signer = self.roles[role] if role != "relayer" else "0x{:040x}".format(99)
        return {
            "id": tx_id,
            "sequence": sequence,
            "chainId": 4663,
            "signerRole": role,
            "signer": signer,
            "nonce": nonce,
            "to": "0x{:040x}".format(target_index),
            "valueWei": value,
            "data": data,
            "calldataSha256": calldata_sha256(data),
            "evidenceSha256": evidence_hashes,
        }

    def build_plan(self, phase: str, instance: str, timestamp: int) -> dict:
        evidence = self.evidence(timestamp)
        hashes = [item["sha256"] for item in evidence]
        if phase == "OPEN":
            transactions = [
                self.transaction("L01", 1, "founder", 7, hashes, value="100"),
                self.transaction("L02", 2, "opener", 3, hashes),
            ]
        elif phase == "COMMIT":
            transactions = [
                self.transaction("L03S", 1, "relayer", 2, hashes),
                self.transaction("L03E", 2, "relayer", 3, hashes),
                self.transaction("L03", 3, "relayer", 4, hashes),
            ]
        elif phase == "TRANCHE":
            suffix = instance.rsplit("_", 1)[-1]
            start_nonce = int(suffix) * 2
            transactions = [
                self.transaction("T{}C".format(suffix), 1, "keeper", start_nonce, hashes),
                self.transaction("T{}E".format(suffix), 2, "keeper", start_nonce + 1, hashes),
            ]
        elif phase == "SEED":
            transactions = [self.transaction("L04", 1, "relayer", 5, hashes)]
        else:
            raise AssertionError("unsupported test phase")
        return {
            "planType": "metf.phase0.founder-phase-plan",
            "schemaVersion": 1,
            "mode": "production",
            "chainId": 4663,
            "phase": phase,
            "phaseInstance": instance,
            "executionMode": "NORMAL",
            "founderInputSha256": hashlib.sha256(self.founder_path.read_bytes()).hexdigest(),
            "deploymentIntentReceiptSha256": hashlib.sha256(
                self.deployment_intent_path.read_bytes()
            ).hexdigest(),
            "deploymentReceiptSha256": hashlib.sha256(
                self.deployment_path.read_bytes()
            ).hexdigest(),
            "notBefore": utc(timestamp + 20),
            "expiresAt": utc(timestamp + 3_600),
            "evidence": evidence,
            "completedPrefix": [],
            "transactions": transactions,
            "planDigest": "0x" + "0" * 64,
            "authorization": {
                "signedAt": utc(timestamp + 10),
                "signer": self.roles["founder"],
                "signatureType": "EIP-191",
                "digest": "0x" + "0" * 64,
                "signature": "0x" + "0" * 130,
            },
        }

    def sign(self, plan: dict) -> None:
        plan["planDigest"] = phase_plan_digest(plan)
        digest = phase_authorization_digest(plan)
        signature = subprocess.run(
            ["cast", "wallet", "sign", digest, "--private-key", TEST_PRIVATE_KEY],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()
        plan["authorization"]["digest"] = digest
        plan["authorization"]["signature"] = signature

    def validate(self, plan: dict | None = None, *, now: int | None = None) -> None:
        current = self.base + 100 if now is None else now
        canonical_transactions = self.canonical_transactions(self.plan)
        with patch("validate_founder_phase.validate_founder_input"), patch(
            "validate_founder_phase._validate_postdeploy_evidence",
            return_value=((self.base, self.base + 3_600), canonical_transactions),
        ), patch(
            "validate_founder_phase.validate_phase_runtime_receipt"
        ):
            validate_founder_phase_plan(
                self.plan if plan is None else plan,
                founder_input_path=self.founder_path,
                deployment_intent_receipt_path=self.deployment_intent_path,
                deployment_receipt_path=self.deployment_path,
                release_manifest_path=self.release_path,
                schema_path=SCHEMA,
                repo_root=self.repo,
                now=current,
            )

    def canonical_transactions(self, plan: dict) -> list[dict]:
        rows = [{"sequence": index} for index in range(1, 51)]
        for authored, (sequence, action) in zip(
            plan["transactions"], _canonical_row_specs(plan)
        ):
            rows[sequence - 1] = {
                "sequence": sequence,
                "phase": "DEPLOYMENT" if sequence <= 24 else "LIFECYCLE",
                "action": action,
                "from": authored["signer"],
                "nonce": str(authored["nonce"]),
                "to": authored["to"],
                "valueWei": authored["valueWei"],
                "calldataMode": "EXACT",
                "calldata": authored["data"],
                "calldataSha256": authored["calldataSha256"],
            }
        return rows

    def runtime_receipt(self, plan: dict) -> dict:
        return {
            "snapshot": {
                "blockNumber": 1,
                "blockHash": "0x" + "1" * 64,
                "timestamp": self.base,
            },
            "transactions": [
                {
                    key: value
                    for key, value in transaction.items()
                    if key not in {"sequence", "chainId", "evidenceSha256"}
                }
                for transaction in plan["transactions"]
            ],
            "completedPrefix": [],
        }

    def test_accepts_fully_bound_short_lived_open_plan(self) -> None:
        self.validate()

    def test_deployment_resume_accepts_the_exact_suffix_after_d01_receipt(self) -> None:
        evidence_hashes = ["a" * 64, "b" * 64, "c" * 64]
        plan = {
            "phase": "DEPLOYMENT",
            "phaseInstance": "DEPLOYMENT",
            "executionMode": "NORMAL",
            "evidence": [{"sha256": value} for value in evidence_hashes],
            "completedPrefix": [
                {
                    "id": "D01",
                    "transactionHash": "0x" + "d" * 64,
                    "blockNumber": 1,
                    "blockHash": "0x" + "e" * 64,
                }
            ],
            "transactions": [],
        }
        for sequence, index in enumerate(range(2, 25), 1):
            data = "0x{:02x}".format(index)
            plan["transactions"].append(
                self.transaction(
                    "D{:02d}".format(index),
                    sequence,
                    "deployer",
                    100 + index,
                    evidence_hashes,
                    target_index=100 + index,
                    data=data,
                )
            )
        validate_phase_transaction_contract(plan, self.roles)

    def test_post_d24_phase_requires_distinct_live_deployment_receipt(self) -> None:
        plan = deepcopy(self.plan)
        plan["deploymentReceiptSha256"] = hashlib.sha256(
            self.deployment_intent_path.read_bytes()
        ).hexdigest()
        self.sign(plan)
        with self.assertRaisesRegex(FounderPhaseError, "distinct live deployment receipt"):
            validate_founder_phase_plan(
                plan,
                founder_input_path=self.founder_path,
                deployment_intent_receipt_path=self.deployment_intent_path,
                deployment_receipt_path=self.deployment_intent_path,
                release_manifest_path=self.release_path,
                schema_path=SCHEMA,
                repo_root=self.repo,
                now=self.base + 100,
            )

    def test_post_signature_tamper_rejects_chain_signer_nonce_target_value_data_evidence_and_order(self) -> None:
        mutations = {}
        value = deepcopy(self.plan)
        value["transactions"][0]["chainId"] = 46630
        mutations["chain"] = value
        value = deepcopy(self.plan)
        value["transactions"][0]["signer"] = self.roles["guardian"]
        mutations["signer"] = value
        value = deepcopy(self.plan)
        value["transactions"][0]["nonce"] += 1
        mutations["nonce"] = value
        value = deepcopy(self.plan)
        value["transactions"][0]["to"] = "0x{:040x}".format(88)
        mutations["target"] = value
        value = deepcopy(self.plan)
        value["transactions"][1]["valueWei"] = "1"
        mutations["value"] = value
        value = deepcopy(self.plan)
        value["transactions"][0]["data"] = "0xabcd"
        mutations["data"] = value
        value = deepcopy(self.plan)
        value["transactions"][0]["evidenceSha256"][0] = "f" * 64
        mutations["evidence"] = value
        value = deepcopy(self.plan)
        value["transactions"].reverse()
        mutations["order"] = value
        value = deepcopy(self.plan)
        value["authorization"]["signedAt"] = utc(self.base + 11)
        mutations["authorization-time"] = value
        for field, mutation in mutations.items():
            with self.subTest(field=field), self.assertRaises(
                (FounderPhaseError, JsonSchemaError)
            ):
                self.validate(mutation)

    def test_rejects_re_signed_wrong_role_order_and_calldata_hash(self) -> None:
        value = deepcopy(self.plan)
        value["transactions"][0]["signerRole"] = "guardian"
        value["transactions"][0]["signer"] = self.roles["guardian"]
        self.sign(value)
        with self.assertRaisesRegex(FounderPhaseError, "signer order"):
            self.validate(value)

        value = deepcopy(self.plan)
        value["transactions"][0]["data"] = "0xabcd"
        self.sign(value)
        with self.assertRaisesRegex(FounderPhaseError, "calldata hash"):
            self.validate(value)

    def test_rejects_re_signed_generator_tampering_against_evidence_bound_plan(self) -> None:
        mutations = []
        value = deepcopy(self.plan)
        value["transactions"][0]["to"] = "0x{:040x}".format(77)
        mutations.append(value)
        value = deepcopy(self.plan)
        value["transactions"][0]["valueWei"] = "101"
        mutations.append(value)
        value = deepcopy(self.plan)
        value["transactions"][0]["nonce"] = 8
        mutations.append(value)
        value = deepcopy(self.plan)
        value["transactions"][0]["data"] = "0xabcd"
        value["transactions"][0]["calldataSha256"] = calldata_sha256("0xabcd")
        mutations.append(value)
        for mutation in mutations:
            self.sign(mutation)
            with self.assertRaisesRegex(FounderPhaseError, "runtime evidence|canonical plan"):
                self.validate(mutation)

    def test_accepts_semantically_bound_dynamic_calldata_even_when_gas_row_is_budget_only(self) -> None:
        rows = self.canonical_transactions(self.plan)
        rows[25]["calldataMode"] = "RUNTIME_HIGH_ENTROPY_UNKNOWN_RECEIPT_AND_SIGNATURE"
        validate_transactions_against_canonical_plan(
            self.plan, rows, self.runtime_receipt(self.plan)
        )

    def test_fresh_independent_phases_cover_72_hours_ten_tranches_and_seed(self) -> None:
        # The durable Founder acceptance may be days old; only each local phase
        # authorization and its receipts have a one-hour clock.
        open_timestamp = self.base
        phase_points = [("OPEN", "OPEN", open_timestamp)]
        window_end = open_timestamp + 72 * 3_600
        # One fresh COMMIT plan spans the final observation band: start
        # checkpoint before windowEnd, end checkpoint and L03 around/after it.
        commit_observed = window_end - 2_200
        phase_points.append(("COMMIT", "COMMIT", commit_observed))
        tranche_start = window_end + 60
        for index in range(1, 11):
            phase_points.append(
                (
                    "TRANCHE",
                    "TRANCHE_{:02d}".format(index),
                    tranche_start + index * 900,
                )
            )
        phase_points.append(("SEED", "SEED", tranche_start + 11 * 900))

        for phase, instance, observed in phase_points:
            with self.subTest(instance=instance):
                plan = self.build_plan(phase, instance, observed)
                now = observed + 30
                validate_phase_clock(
                    plan,
                    now=now,
                    evidence_window=(observed, observed + 3_600),
                )
                validate_phase_transaction_contract(plan, self.roles)
        self.assertGreater(commit_observed + 3_600, window_end)
        self.assertGreater(phase_points[-1][2], window_end)
        self.assertEqual(
            [instance for phase, instance, _ in phase_points if phase == "TRANCHE"],
            ["TRANCHE_{:02d}".format(index) for index in range(1, 11)],
        )

    def test_rejects_stale_or_cross_window_phase_authorization(self) -> None:
        with self.assertRaisesRegex(FounderPhaseError, "not currently executable"):
            self.validate(now=self.base + 3_601)
        plan = deepcopy(self.plan)
        plan["authorization"]["signedAt"] = utc(self.base - 1)
        with self.assertRaisesRegex(FounderPhaseError, "outside the fresh evidence"):
            self.validate(plan)

    def test_rejects_symlinked_phase_evidence(self) -> None:
        link = self.repo / "admission-link.json"
        link.symlink_to(self.admission_path)
        plan = deepcopy(self.plan)
        plan["evidence"][0]["file"] = link.relative_to(self.repo).as_posix()
        self.sign(plan)
        with self.assertRaisesRegex(FounderPhaseError, "missing or symlinked"):
            self.validate(plan)

    def test_example_is_deliberately_invalid(self) -> None:
        example = json.loads(
            (ROOT / "config" / "founder-input.phase-plan.example.json").read_text(
                encoding="utf-8"
            )
        )
        with self.assertRaises(JsonSchemaError):
            validate_json_schema(example, SCHEMA)


if __name__ == "__main__":
    unittest.main()
