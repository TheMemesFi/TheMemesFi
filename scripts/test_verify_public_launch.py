from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_validate_public_deployment as public_validation
from verify_public_launch import (
    GATE_SOURCE_PATHS,
    PublicLaunchGateError,
    verify_live_probe_blocks,
    verify_live_quote_outputs,
    verify_public_launch,
)


class SequenceClock:
    def __init__(self, *timestamps: int) -> None:
        self.values = list(timestamps)

    def __call__(self) -> datetime:
        return datetime.fromtimestamp(self.values.pop(0), tz=timezone.utc)


class PublicLaunchGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = public_validation.PublicDeploymentValidationTests(
            methodName="test_accepts_exact_content_addressed_live_receipt"
        )
        self.fixture.setUp()
        self.root = self.fixture.root.resolve()
        shutil.copyfile(
            Path(__file__).resolve().parents[1] / "release" / "public-launch-attestation.schema.json",
            self.root / "release" / "public-launch-attestation.schema.json",
        )
        self.receipt_path = self.fixture.candidate_path.resolve()
        self.deployment_path = (
            self.root / self.fixture.public["evidence"]["deploymentReceipt"]["path"]
        )
        self.checkpoint_path = (
            self.root / self.fixture.public["evidence"]["canonicalCheckpoint"]["path"]
        )
        self.attestation_path = self.fixture.evidence_root / "generated-public-launch-attestation.json"
        self.final_receipt_path = self.root / "deployments" / "public" / "46630.json"
        self.calls: list[str] = []

    def tearDown(self) -> None:
        self.fixture.tearDown()

    def _checkpoint(self) -> dict:
        return json.loads(self.checkpoint_path.read_text(encoding="utf-8"))

    def _probes(self) -> dict:
        quote_path = self.root / self.fixture.public["evidence"]["quoteService"]["path"]
        return json.loads(quote_path.read_text(encoding="utf-8"))["probes"]

    def _sources(self, _root: Path, _commit: str) -> list[dict[str, str]]:
        self.calls.append("sources")
        return [{"path": path, "sha256": str(index + 1) * 64} for index, path in enumerate(GATE_SOURCE_PATHS)]

    def _builder(self, **kwargs: object) -> dict:
        self.calls.append("builder")
        checkpoint = self._checkpoint()
        output = kwargs["output_path"]
        assert isinstance(output, Path)
        output.write_bytes(
            (json.dumps(checkpoint, sort_keys=True, separators=(",", ":")) + "\n").encode()
        )
        return checkpoint

    def _collector(self, _receipt: Path, **_kwargs: object) -> dict:
        self.calls.append("collector")
        return self._probes()

    def _block_observer(self, _probes: dict, **_kwargs: object) -> dict:
        self.calls.append("observer")
        attestation_path = self.root / self.fixture.public["evidence"]["launchAttestation"]["path"]
        return json.loads(attestation_path.read_text(encoding="utf-8"))["liveProbeBlocks"]

    def _quote_verifier(self, _candidate: dict, probes: dict, **_kwargs: object) -> dict:
        self.calls.append("quote-verifier")
        return {
            "status": "passed",
            "challengeSetSha256": public_validation.sha(
                (json.dumps(probes, sort_keys=True, separators=(",", ":")) + "\n").encode()
            ),
            "verifierSourceSha256": public_validation.sha(
                (self.root / "website" / "tests" / "live-quote-attestation.test.ts").read_bytes()
            ),
        }

    def _validator(self, _receipt: Path, **_kwargs: object) -> dict:
        self.calls.append("validator")
        return json.loads(self.receipt_path.read_text(encoding="utf-8"))

    def _final_validator(self, receipt: Path, **_kwargs: object) -> dict:
        self.calls.append("final-validator")
        return json.loads(receipt.read_text(encoding="utf-8"))

    def _verify(self, **overrides: object) -> dict:
        arguments = {
            "receipt_path": self.receipt_path,
            "deployment_path": self.deployment_path,
            "attestation_output": self.attestation_path,
            "final_receipt_output": self.final_receipt_path,
            "l2_rpc_url": "https://rpc.testnet.chain.robinhood.com",
            "l1_rpc_url": "https://ethereum-sepolia-rpc.publicnode.com",
            "repo_root": self.root,
            "builder": self._builder,
            "collector": self._collector,
            "validator": self._validator,
            "final_validator": self._final_validator,
            "block_observer": self._block_observer,
            "quote_verifier": self._quote_verifier,
            "source_verifier": self._sources,
            "clock": SequenceClock(1_800_000_199, 1_800_000_204),
        }
        arguments.update(overrides)
        return verify_public_launch(**arguments)

    def test_runs_sources_builder_live_challenges_and_validator_before_attesting(self) -> None:
        attestation = self._verify()
        self.assertEqual(self.calls, ["sources", "validator", "builder", "collector", "observer", "quote-verifier", "final-validator"])
        self.assertTrue(self.attestation_path.is_file())
        self.assertTrue(self.final_receipt_path.is_file())
        self.assertEqual(attestation["status"], "passed")
        self.assertEqual(set(attestation["liveProbes"]), {"finalizedBuy", "recoverySell", "degradedSell"})
        self.assertEqual(attestation["canonicalCheckpoint"]["sha256"], self.fixture.public["evidence"]["canonicalCheckpoint"]["sha256"])
        self.assertEqual(
            attestation["liveCheckpoint"]["path"],
            self.attestation_path.with_name("public-launch-live-checkpoint.json").resolve().relative_to(self.root).as_posix(),
        )
        self.assertEqual(attestation["l1ConfirmationReceipt"], self._checkpoint()["l1Confirmation"]["receipt"])
        self.assertEqual(len(attestation["gateSources"]), 9)
        final_receipt = json.loads(self.final_receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(final_receipt["receiptType"], "metf.phase0.public-deployment")
        self.assertEqual(final_receipt["status"], "verified-live")
        self.assertEqual(
            final_receipt["evidence"]["launchAttestation"]["path"],
            self.attestation_path.resolve().relative_to(self.root).as_posix(),
        )
        self.assertEqual(
            json.loads(self.receipt_path.read_text(encoding="utf-8"))["status"],
            "launch-candidate",
        )

    def test_rejects_stale_live_challenge_without_attestation(self) -> None:
        probes = self._probes()
        probes["finalizedBuy"]["passedAtUtc"] = "2027-01-15T08:00:00.000Z"

        def stale_collector(_receipt: Path, **_kwargs: object) -> dict:
            self.calls.append("collector")
            return probes

        with self.assertRaisesRegex(PublicLaunchGateError, "not fresh"):
            self._verify(collector=stale_collector)
        self.assertFalse(self.attestation_path.exists())
        self.assertFalse(self.final_receipt_path.exists())

    def test_rejects_checkpoint_bytes_not_bound_by_public_receipt(self) -> None:
        self.checkpoint_path.write_bytes(self.checkpoint_path.read_bytes() + b" ")
        with self.assertRaisesRegex(PublicLaunchGateError, "archived checkpoint differs"):
            self._verify()
        self.assertFalse(self.attestation_path.exists())
        self.assertFalse(self.final_receipt_path.exists())

    def test_rejects_ci_checkout_not_equal_to_receipt_commit(self) -> None:
        with self.assertRaisesRegex(PublicLaunchGateError, "CI checkout commit"):
            self._verify(expected_ci_commit="b" * 40)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.attestation_path.exists())

    def test_independent_l2_observer_reconstructs_each_quote_block_header(self) -> None:
        fixture_attestation_path = self.root / self.fixture.public["evidence"]["launchAttestation"]["path"]
        fixture_attestation = json.loads(fixture_attestation_path.read_text(encoding="utf-8"))
        raw_by_mode = {
            mode: (self.root / reference["path"]).read_bytes()
            for mode, reference in fixture_attestation["liveProbeBlocks"].items()
        }
        modes = ("finalizedBuy", "recoverySell", "degradedSell")
        calls: list[str] = []

        def transport(payload: bytes) -> bytes:
            request = json.loads(payload)
            calls.append(request["method"])
            if request["method"] == "eth_chainId":
                return json.dumps({"jsonrpc": "2.0", "id": 200, "result": hex(46630)}).encode()
            mode = modes[request["id"] - 201]
            return raw_by_mode[mode]

        observed = verify_live_probe_blocks(
            self._probes(),
            chain_id=46630,
            rpc_url="https://independent.testnet-rpc.invalid",
            evidence_root=self.fixture.evidence_root,
            repo_root=self.root,
            rpc_transport=transport,
        )
        self.assertEqual(set(observed), set(modes))
        self.assertEqual(calls, ["eth_chainId", "eth_getBlockByNumber", "eth_getBlockByNumber", "eth_getBlockByNumber"])

        forged = self._probes()
        forged["finalizedBuy"]["observedBlock"]["hash"] = public_validation.hash32(999)
        with self.assertRaisesRegex(PublicLaunchGateError, "independent L2 header"):
            verify_live_probe_blocks(
                forged,
                chain_id=46630,
                rpc_url="https://independent.testnet-rpc.invalid",
                evidence_root=self.fixture.evidence_root,
                repo_root=self.root,
                rpc_transport=transport,
            )

    def test_python_to_vitest_quote_verifier_binds_exact_candidate_and_challenges(self) -> None:
        candidate = json.loads(self.receipt_path.read_text(encoding="utf-8"))
        completed = subprocess.CompletedProcess(
            args=["vitest"],
            returncode=0,
            stdout="LIVE_QUOTE_ATTESTATION_PASS\n",
            stderr="",
        )
        with patch("verify_public_launch.validate_executable", return_value=Path("/bin/true")), patch(
            "verify_public_launch.subprocess.run", return_value=completed
        ) as run:
            result = verify_live_quote_outputs(
                candidate,
                self._probes(),
                rpc_url="https://independent.testnet-rpc.invalid",
                repo_root=self.root,
            )
        self.assertEqual(result["status"], "passed")
        invocation = run.call_args
        self.assertIn("tests/live-quote-attestation.test.ts", invocation.args[0])
        manifest = json.loads(invocation.kwargs["env"]["METF_LIVE_QUOTE_MANIFEST_JSON"])
        self.assertEqual(manifest["candidate"], candidate)
        self.assertEqual(set(manifest["probes"]), {"finalizedBuy", "recoverySell", "degradedSell"})
        self.assertEqual(
            invocation.kwargs["env"]["METF_ATTESTATION_RPC_URL"],
            "https://independent.testnet-rpc.invalid",
        )

        without_marker = subprocess.CompletedProcess(args=["vitest"], returncode=0, stdout="", stderr="")
        with patch("verify_public_launch.validate_executable", return_value=Path("/bin/true")), patch(
            "verify_public_launch.subprocess.run", return_value=without_marker
        ):
            with self.assertRaisesRegex(PublicLaunchGateError, "recomputation failed"):
                verify_live_quote_outputs(
                    candidate,
                    self._probes(),
                    rpc_url="https://independent.testnet-rpc.invalid",
                    repo_root=self.root,
                )

    def test_cli_fails_closed_without_both_rpc_urls(self) -> None:
        environment = dict(os.environ)
        environment.pop("METF_ATTESTATION_RPC_URL", None)
        environment.pop("METF_L1_RPC_URL", None)
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("verify_public_launch.py")),
                "--receipt",
                str(self.receipt_path),
                "--deployment",
                str(self.deployment_path),
                "--attestation-output",
                str(self.attestation_path),
                "--final-receipt-output",
                str(self.final_receipt_path),
                "--repo-root",
                str(self.root),
            ],
            cwd=Path(__file__).resolve().parents[1],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("public launch gate failed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.attestation_path.exists())
        self.assertFalse(self.final_receipt_path.exists())

    def test_manual_ci_workflow_runs_release_then_pinned_signed_launch_gate(self) -> None:
        workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "verify-public-launch.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("environment: production", workflow)
        self.assertIn("python3 scripts/verify_public_launch.py", workflow)
        self.assertIn("METF_ATTESTATION_RPC_URL: ${{ secrets.METF_ATTESTATION_RPC_URL }}", workflow)
        self.assertIn("METF_L1_RPC_URL: ${{ secrets.METF_L1_RPC_URL }}", workflow)
        self.assertIn("./scripts/verify-release.sh", workflow)
        self.assertIn("--final-receipt-output", workflow)
        self.assertIn("deployments/public/${{ inputs.chain_id }}.json", workflow)
        self.assertIn("id-token: write", workflow)
        self.assertIn("attestations: write", workflow)
        self.assertIn("actions/attest-build-provenance@0f67c3f4856b2e3261c31976d6725780e5e4c373", workflow)
        self.assertEqual(workflow.count("gh attestation verify"), 2)
        self.assertIn("--signer-workflow \"$SIGNER_WORKFLOW\"", workflow)
        self.assertIn("--source-digest \"$GITHUB_SHA\"", workflow)
        self.assertIn("--signer-digest \"$GITHUB_SHA\"", workflow)
        self.assertIn("--bundle \"$BUNDLE_PATH\"", workflow)
        self.assertNotIn("push:", workflow)
        self.assertNotIn("pull_request:", workflow)


if __name__ == "__main__":
    unittest.main()
