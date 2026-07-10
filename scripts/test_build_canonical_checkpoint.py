from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Optional
import unittest

from build_canonical_checkpoint import CheckpointBuildError, build_canonical_checkpoint
import test_validate_public_deployment as public_validation


class CanonicalCheckpointBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = public_validation.PublicDeploymentValidationTests(
            methodName="test_accepts_exact_content_addressed_live_receipt"
        )
        self.fixture.setUp()
        self.root = self.fixture.root
        self.deployment_path = self.root / self.fixture.public["evidence"]["deploymentReceipt"]["path"]
        self.public_path = self.fixture.public_path
        self.output_path = self.fixture.evidence_root / "generated-canonical-checkpoint.json"
        blockscout_path = self.root / self.fixture.public["evidence"]["canonicalCheckpoint"]["path"]
        checkpoint = json.loads(blockscout_path.read_text(encoding="utf-8"))
        self.raw_blockscout_path = self.root / checkpoint["blockscout"]["response"]["path"]
        self.blockscout_raw = self.raw_blockscout_path.read_bytes()
        self.raw_blockscout_path.unlink()
        fixture_l1_path = self.root / checkpoint["l1Confirmation"]["receipt"]["path"]
        self.l1_receipt_raw = fixture_l1_path.read_bytes()
        fixture_l1_path.unlink()
        self.generated_raw_path = self.output_path.with_name(
            "blockscout-block-100-{}.json".format(hashlib.sha256(self.blockscout_raw).hexdigest())
        )
        self.generated_l1_path = self.output_path.with_name(
            "l1-confirmation-{}-{}.json".format(
                checkpoint["l1Confirmation"]["transactionHash"][2:],
                hashlib.sha256(self.l1_receipt_raw).hexdigest(),
            )
        )
        self.requests: list[dict] = []
        self.l1_requests: list[dict] = []

    def tearDown(self) -> None:
        self.fixture.tearDown()

    def _block(self) -> dict:
        material = self.fixture.checkpoint_material
        return {
            "parentHash": public_validation.hash32(201),
            "sha3Uncles": public_validation.hash32(202),
            "miner": public_validation.address(203),
            "stateRoot": material["stateRoot"],
            "transactionsRoot": public_validation.hash32(204),
            "receiptsRoot": public_validation.hash32(205),
            "logsBloom": "0x" + "00" * 256,
            "difficulty": "0x1",
            "number": "0x69",
            "gasLimit": hex(30_000_000),
            "gasUsed": hex(1_000_000),
            "timestamp": hex(1_800_000_050),
            "extraData": "0x" + b"metf-checkpoint".hex(),
            "mixHash": public_validation.hash32(206),
            "nonce": "0x" + "00" * 8,
            "hash": material["blockHash"],
        }

    def _deployment_block(self) -> dict:
        material = self.fixture.checkpoint_material
        return {
            "parentHash": public_validation.hash32(191),
            "sha3Uncles": public_validation.hash32(192),
            "miner": public_validation.address(193),
            "stateRoot": material["stateRoot"],
            "transactionsRoot": public_validation.hash32(194),
            "receiptsRoot": public_validation.hash32(195),
            "logsBloom": "0x" + "00" * 256,
            "difficulty": "0x1",
            "number": "0x64",
            "gasLimit": hex(30_000_000),
            "gasUsed": hex(900_000),
            "timestamp": hex(1_800_000_000),
            "extraData": "0x" + b"metf-deployment".hex(),
            "mixHash": public_validation.hash32(196),
            "nonce": "0x" + "00" * 8,
            "hash": material["deploymentBlockHash"],
        }

    def _transport(self, payload: bytes) -> bytes:
        request = json.loads(payload)
        self.requests.append(request)
        method = request["method"]
        if method == "eth_chainId":
            result = hex(self.fixture.public["chainId"])
        elif method == "eth_getBlockByNumber":
            self.assertEqual(request["params"], ["0x64", False])
            result = self._deployment_block()
        elif method == "eth_getBlockByHash":
            self.assertEqual(
                request["params"],
                [self.fixture.checkpoint_material["blockHash"], False],
            )
            result = self._block()
        elif method == "eth_getProof":
            requested_address, slots, block = request["params"]
            self.assertEqual(block, "0x69")
            if requested_address == self.fixture.task10["contracts"]["zapRouter"]["address"]:
                self.assertEqual(slots, [hex(slot) for slot in range(17)])
            elif requested_address == self.fixture.task10["contracts"]["genesisEscrow"]["address"]:
                self.assertEqual(slots, [hex(slot) for slot in range(39)])
            else:
                self.assertEqual(slots, [])
            result = self.fixture.checkpoint_material["proofsByAddress"][requested_address.lower()]
        else:  # pragma: no cover - exact method set is asserted by the test
            raise AssertionError("unexpected RPC method {}".format(method))
        return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()

    def _l1_transport(self, payload: bytes) -> bytes:
        request = json.loads(payload)
        self.l1_requests.append(request)
        if request["method"] == "eth_chainId":
            result = hex(11_155_111)
            return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
        if request["method"] == "eth_getTransactionReceipt":
            self.assertEqual(request["params"], [public_validation.hash32(302)])
            return self.l1_receipt_raw
        raise AssertionError("unexpected L1 RPC method {}".format(request["method"]))

    def _build(self, *, blockscout_raw: Optional[bytes] = None) -> dict:
        return build_canonical_checkpoint(
            deployment_path=self.deployment_path,
            public_draft_path=self.public_path,
            output_path=self.output_path,
            rpc_url="https://rpc.testnet.chain.robinhood.com",
            l1_rpc_url="https://ethereum-sepolia-rpc.publicnode.com",
            repo_root=self.root,
            rpc_transport=self._transport,
            l1_rpc_transport=self._l1_transport,
            blockscout_fetcher=lambda _url: self.blockscout_raw if blockscout_raw is None else blockscout_raw,
            clock=lambda: datetime.fromtimestamp(1_800_000_003, tz=timezone.utc),
        )

    def test_builds_and_self_validates_full_29_binding_checkpoint(self) -> None:
        checkpoint = self._build()
        self.assertTrue(self.output_path.is_file())
        self.assertTrue(self.generated_raw_path.is_file())
        self.assertTrue(self.generated_l1_path.is_file())
        self.assertEqual(checkpoint["rawHeader"], self.fixture.checkpoint_material["rawHeader"])
        self.assertEqual(checkpoint["block"]["stateRoot"], self.fixture.checkpoint_material["stateRoot"])
        self.assertEqual(len(checkpoint["accounts"]["contracts"]), 8)
        self.assertEqual(len(checkpoint["accounts"]["tokens"]), 5)
        self.assertEqual(len(checkpoint["accounts"]["infrastructure"]), 5)
        self.assertEqual(len(checkpoint["accounts"]["underlyingInfrastructure"]), 6)
        self.assertEqual(len(checkpoint["accounts"]["routePools"]), 5)
        methods = [request["method"] for request in self.requests]
        self.assertEqual(methods.count("eth_getProof"), 29)
        self.assertEqual(methods.count("eth_getBlockByNumber"), 1)
        self.assertEqual(methods.count("eth_getBlockByHash"), 1)
        self.assertEqual([request["method"] for request in self.l1_requests], ["eth_chainId", "eth_getTransactionReceipt"])

    def test_fails_without_publishing_when_blockscout_commitment_is_not_finalized(self) -> None:
        response = json.loads(self.blockscout_raw)
        response["arbitrum"]["commitment_transaction"]["status"] = "pending"
        raw = json.dumps(response, sort_keys=True, separators=(",", ":")).encode()
        with self.assertRaisesRegex(Exception, "state confirmation"):
            self._build(blockscout_raw=raw)
        self.assertFalse(self.output_path.exists())
        self.assertFalse(self.generated_raw_path.exists())
        self.assertFalse(self.generated_l1_path.exists())

    def test_fails_without_publishing_on_rpc_header_mismatch(self) -> None:
        original = self._deployment_block

        def wrong_block() -> dict:
            value = original()
            value["hash"] = public_validation.hash32(999)
            return value

        self._deployment_block = wrong_block  # type: ignore[method-assign]
        with self.assertRaisesRegex(CheckpointBuildError, "differs from the Task-10"):
            self._build()
        self.assertFalse(self.output_path.exists())
        self.assertFalse(self.generated_raw_path.exists())
        self.assertFalse(self.generated_l1_path.exists())

    def test_direct_cli_entrypoint_loads_repo_proof_modules(self) -> None:
        result = subprocess.run(
            [sys.executable, "scripts/build_canonical_checkpoint.py", "--help"],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--public-draft", result.stdout)

    def test_cli_fails_closed_without_rpc_secret_and_writes_no_evidence(self) -> None:
        environment = dict(os.environ)
        environment.pop("METF_CHECKPOINT_RPC_URL", None)
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("build_canonical_checkpoint.py")),
                "--deployment",
                str(self.deployment_path),
                "--public-draft",
                str(self.public_path),
                "--output",
                str(self.output_path),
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
        self.assertIn("canonical checkpoint build failed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.output_path.exists())


if __name__ == "__main__":
    unittest.main()
