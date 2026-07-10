#!/usr/bin/env python3

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from json_schema import JsonSchemaError, validate_json_schema
from validate_founder_input import (
    FounderInputError,
    _git,
    _validate_release_manifest_evidence,
    _verify_release_tag,
    _verify_source_archive_boundary,
    founder_acceptance_digest,
    validate_founder_input,
)
from validate_manifest import _manifest_digest


ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "config" / "founder-input.schema.json"
TEST_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_FOUNDER = "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266"


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def run(root: Path, *arguments: str) -> str:
    return subprocess.run(
        arguments,
        cwd=str(root),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout.strip()


class FounderInputValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.repo = base / "repo"
        self.package = base / "package"
        self.repo.mkdir()
        self.package.mkdir()
        run(self.repo, "git", "init", "-q")
        run(self.repo, "git", "config", "user.email", "release@example.invalid")
        run(self.repo, "git", "config", "user.name", "release test")
        run(
            self.repo,
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/thememeetf/meme-etf.git",
        )
        (self.repo / "product.txt").write_text("tested source\n", encoding="utf-8")
        run(self.repo, "git", "add", ".")
        run(self.repo, "git", "commit", "-qm", "source A")
        self.source_commit = run(self.repo, "git", "rev-parse", "HEAD")
        self.source_tree = run(self.repo, "git", "rev-parse", "HEAD^{tree}")
        run(
            self.repo,
            "git",
            "tag",
            "-a",
            "v1.0.0-rc.1",
            self.source_commit,
            "-m",
            "test-only annotated release tag",
        )

        evidence = (
            self.repo
            / "release"
            / "evidence"
            / "4663"
            / self.source_commit
            / "release-run"
            / "test-result.json"
        )
        evidence.parent.mkdir(parents=True)
        evidence.write_text('{"status":"PASS"}\n', encoding="utf-8")
        run(self.repo, "git", "add", ".")
        run(self.repo, "git", "commit", "-qm", "archive evidence B")
        self.archive_commit = run(self.repo, "git", "rev-parse", "HEAD")
        self.archive_tree = run(self.repo, "git", "rev-parse", "HEAD^{tree}")

        self.release = {
            "manifestType": "metf.phase0.release-verification",
            "subject": {
                "commit": self.archive_commit,
                "tree": self.archive_tree,
                "clean": True,
            },
            "evidence": [
                {
                    "path": evidence.relative_to(self.repo).as_posix(),
                    "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                    "chainId": 4663,
                    "testedCommit": self.source_commit,
                    "archiveCommit": self.archive_commit,
                }
            ],
            "runEvidence": [
                {
                    "path": "test-result.json",
                    "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                }
            ],
        }
        self.release_path = self.package / "manifest.json"
        self.release_path.write_bytes(canonical(self.release))

        addresses = {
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
        addresses["founder"] = TEST_FOUNDER
        self.deployment = {
            "receiptType": "metf.phase0.deployment",
            "schemaVersion": 1,
            "deploymentStatus": "dry-run",
            "chainId": 4663,
            "gitCommit": self.source_commit,
            "sourceManifest": {"gitCommit": self.source_commit},
            "deploymentIntent": {"signer": addresses["deployer"]},
            "roles": {
                role: addresses[role]
                for role in (
                    "guardian",
                    "feeRecipient",
                    "opener",
                    "keeper",
                    "capacitySigner",
                    "founder",
                )
            },
        }
        self.deployment_path = self.package / "deployment.json"
        self.deployment_path.write_bytes(canonical(self.deployment))
        self.manifest = {
            "manifestType": "metf.phase0.founder-input",
            "schemaVersion": 2,
            "mode": "production",
            "chainId": 4663,
            "release": {
                "sourceCommit": self.source_commit,
                "sourceTree": self.source_tree,
                "evidenceArchiveCommit": self.archive_commit,
                "evidenceArchiveTree": self.archive_tree,
                "tag": "v1.0.0-rc.1",
                "tagSigner": {
                    "format": "ssh",
                    "principal": "release@thememeetf.com",
                    "fingerprint": "SHA256:AAAAAAAAAAAAAAAAAAAAAA",
                    "publicKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA test",
                },
                "repository": "https://github.com/thememeetf/meme-etf",
                "remoteRef": "refs/heads/main",
                "remoteRefCommit": self.archive_commit,
                "remoteTagObject": run(self.repo, "git", "rev-parse", "refs/tags/v1.0.0-rc.1"),
                "license": "MIT",
                "releaseManifestSha256": hashlib.sha256(
                    self.release_path.read_bytes()
                ).hexdigest(),
            },
            "deployment": {
                "intentReceiptSha256": hashlib.sha256(
                    self.deployment_path.read_bytes()
                ).hexdigest()
            },
            "roles": addresses,
            "feeBeneficiary": {
                "publicName": "Meme ETF",
                "jurisdiction": "CH",
                "feeRecipient": addresses["feeRecipient"],
                "taxDisclosureUrl": "https://thememeetf.com/fees",
            },
            "domain": {
                "productionUrl": "https://thememeetf.com",
                "dnsResponsiblePublicName": "Meme ETF",
                "deploymentReceiptUrl": "https://thememeetf.com/deployment.json",
            },
            "monitoring": {
                "publicStatusUrl": "https://thememeetf.com/status",
                "alarmChannelReference": "private incident channel",
                "responsiblePublicName": "Meme ETF",
                "responseTargetMinutes": 15,
            },
            "distribution": {
                "targetRegions": ["CH"],
                "excludedRegions": ["US"],
                "disclaimerUrl": "https://thememeetf.com/risk",
            },
            "riskAcceptance": {
                "unauditedAccepted": True,
                "noMultisigAccepted": True,
                "singleKeyGuardianAccepted": True,
                "feeModelAccepted": True,
                "foreignTokenAndTotalLossRiskAccepted": True,
                "noPriceFloorAccepted": True,
                "durableReleaseOnlyAccepted": True,
                "freshPhaseAuthorizationRequired": True,
                "signedAt": "2026-07-10T00:00:00Z",
                "signer": addresses["founder"],
                "signatureType": "EIP-191",
                "digest": "0x" + "0" * 64,
                "signature": "0x" + "0" * 130,
            },
        }
        self.sign(self.manifest)
        tag_object = run(self.repo, "git", "rev-parse", "refs/tags/v1.0.0-rc.1")
        tag_bytes = _git(self.repo, "cat-file", "tag", tag_object)
        self.tag_fixture = {
            "fixtureType": "metf.test-only.annotated-tag-trust",
            "schemaVersion": 1,
            "tag": "v1.0.0-rc.1",
            "targetCommit": self.source_commit,
            "tagObject": tag_object,
            "tagObjectSha256": hashlib.sha256(tag_bytes).hexdigest(),
            "tagSigner": dict(self.manifest["release"]["tagSigner"]),
            "remoteRef": "refs/heads/main",
            "remoteRefCommit": self.archive_commit,
            "remoteTagObject": tag_object,
        }

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def sign(self, value: dict) -> None:
        digest = founder_acceptance_digest(value)
        signature = subprocess.run(
            ["cast", "wallet", "sign", digest, "--private-key", TEST_PRIVATE_KEY],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()
        value["riskAcceptance"]["digest"] = digest
        value["riskAcceptance"]["signature"] = signature

    def validate(
        self,
        value: dict | None = None,
        *,
        real_release: bool = False,
        real_deployment: bool = False,
        tag_fixture: dict | None = None,
    ) -> None:
        patches = []
        if not real_release:
            patches.append(patch("validate_founder_input._validate_release_manifest_evidence"))
        if not real_deployment:
            patches.append(patch("validate_founder_input._validate_deployment_receipt"))
        for current in patches:
            current.start()
        try:
            validate_founder_input(
                self.manifest if value is None else value,
                schema_path=SCHEMA,
                deployment_receipt_path=self.deployment_path,
                release_manifest_path=self.release_path,
                repo_root=self.repo,
                test_tag_trust_fixture=self.tag_fixture if tag_fixture is None else tag_fixture,
            )
        finally:
            for current in reversed(patches):
                current.stop()

    def test_accepts_durable_release_without_live_capacity_or_expiry(self) -> None:
        self.validate()
        self.assertNotIn("capital", self.manifest)
        self.assertNotIn("launchTimes", self.manifest)

    def test_durable_acceptance_does_not_expire_but_rejects_future_date(self) -> None:
        old = deepcopy(self.manifest)
        old["riskAcceptance"]["signedAt"] = "2020-01-01T00:00:00Z"
        self.sign(old)
        self.validate(old)
        future = deepcopy(self.manifest)
        future["riskAcceptance"]["signedAt"] = "2099-01-01T00:00:00Z"
        self.sign(future)
        with self.assertRaisesRegex(FounderInputError, "future-dated"):
            self.validate(future)

    def test_binds_every_role_to_content_addressed_deployment_receipt(self) -> None:
        for index, role in enumerate(self.manifest["roles"], 20):
            with self.subTest(role=role):
                value = deepcopy(self.manifest)
                value["roles"][role] = "0x{:040x}".format(index)
                if role == "feeRecipient":
                    value["feeBeneficiary"]["feeRecipient"] = value["roles"][role]
                if role == "founder":
                    value["riskAcceptance"]["signer"] = value["roles"][role]
                self.sign(value)
                with self.assertRaisesRegex(FounderInputError, "role {}|signature".format(role)):
                    self.validate(value)

    def test_fee_beneficiary_explicitly_binds_fee_recipient(self) -> None:
        value = deepcopy(self.manifest)
        value["feeBeneficiary"]["feeRecipient"] = value["roles"]["guardian"]
        self.sign(value)
        with self.assertRaisesRegex(FounderInputError, "FeeBeneficiary"):
            self.validate(value)

    def test_rejects_non_evidence_change_between_source_a_and_archive_b(self) -> None:
        (self.repo / "product.txt").write_text("changed after tests\n", encoding="utf-8")
        run(self.repo, "git", "add", ".")
        run(self.repo, "git", "commit", "-qm", "bad archive mutation")
        bad_archive = run(self.repo, "git", "rev-parse", "HEAD")
        bad_tree = run(self.repo, "git", "rev-parse", "HEAD^{tree}")
        value = deepcopy(self.manifest)
        value["release"]["evidenceArchiveCommit"] = bad_archive
        value["release"]["evidenceArchiveTree"] = bad_tree
        release = deepcopy(self.release)
        release["subject"]["commit"] = bad_archive
        release["subject"]["tree"] = bad_tree
        release["evidence"][0]["archiveCommit"] = bad_archive
        self.release_path.write_bytes(canonical(release))
        value["release"]["releaseManifestSha256"] = hashlib.sha256(
            self.release_path.read_bytes()
        ).hexdigest()
        self.sign(value)
        with self.assertRaisesRegex(FounderInputError, "non-evidence source changed"):
            self.validate(value)

    def test_production_rejects_unsigned_tag_and_fixture_is_test_only(self) -> None:
        with patch("validate_founder_input._validate_release_manifest_evidence"), patch(
            "validate_founder_input._validate_deployment_receipt"
        ), self.assertRaisesRegex(FounderInputError, "fingerprint|signed"):
            validate_founder_input(
                self.manifest,
                schema_path=SCHEMA,
                deployment_receipt_path=self.deployment_path,
                release_manifest_path=self.release_path,
                repo_root=self.repo,
                test_tag_trust_fixture=None,
            )
        forged = deepcopy(self.tag_fixture)
        forged["tagObjectSha256"] = "f" * 64
        with self.assertRaisesRegex(FounderInputError, "test tag trust fixture"):
            self.validate(tag_fixture=forged)

    def test_rejects_lightweight_tag_even_when_it_points_to_source_a(self) -> None:
        run(self.repo, "git", "tag", "v1.0.0-rc.2", self.source_commit)
        value = deepcopy(self.manifest)
        value["release"]["tag"] = "v1.0.0-rc.2"
        self.sign(value)
        with self.assertRaisesRegex(FounderInputError, "annotated"):
            self.validate(value)

    def test_ssh_tag_verification_binds_principal_public_key_and_fingerprint(self) -> None:
        key = Path(self.temporary.name) / "release-signing-key"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        public_key = key.with_suffix(".pub").read_text(encoding="utf-8").strip()
        fingerprint_output = subprocess.run(
            ["ssh-keygen", "-lf", str(key.with_suffix(".pub")), "-E", "sha256"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        fingerprint = re.search(r"\b(SHA256:[A-Za-z0-9+/]+)\b", fingerprint_output).group(1)
        run(
            self.repo,
            "git",
            "-c",
            "gpg.format=ssh",
            "-c",
            "user.signingkey={}".format(key),
            "tag",
            "-s",
            "v1.0.0-rc.3",
            self.source_commit,
            "-m",
            "signed release",
        )
        tag_object = run(self.repo, "git", "rev-parse", "refs/tags/v1.0.0-rc.3")
        signer = {
            "format": "ssh",
            "principal": "release@thememeetf.com",
            "fingerprint": fingerprint,
            "publicKey": public_key,
        }
        _verify_release_tag(
            repo_root=self.repo,
            tag="v1.0.0-rc.3",
            source_commit=self.source_commit,
            tag_signer=signer,
            expected_tag_object=tag_object,
        )
        signer["fingerprint"] = "SHA256:AAAAAAAAAAAAAAAAAAAAAA"
        with self.assertRaisesRegex(FounderInputError, "fingerprint"):
            _verify_release_tag(
                repo_root=self.repo,
                tag="v1.0.0-rc.3",
                source_commit=self.source_commit,
                tag_signer=signer,
                expected_tag_object=tag_object,
            )

    def test_historical_evidence_keeps_its_original_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            run(repo, "git", "init", "-q")
            run(repo, "git", "config", "user.email", "release@example.invalid")
            run(repo, "git", "config", "user.name", "release test")
            (repo / "product.txt").write_text("historical source\n", encoding="utf-8")
            run(repo, "git", "add", ".")
            run(repo, "git", "commit", "-qm", "historical source")
            historical_source = run(repo, "git", "rev-parse", "HEAD")
            old_path = (
                repo
                / "release"
                / "evidence"
                / "46630"
                / historical_source
                / "old.json"
            )
            old_path.parent.mkdir(parents=True)
            old_path.write_text('{"status":"PASS"}\n', encoding="utf-8")
            run(repo, "git", "add", ".")
            run(repo, "git", "commit", "-qm", "historical archive")
            historical_archive = run(repo, "git", "rev-parse", "HEAD")
            (repo / "product.txt").write_text("current source\n", encoding="utf-8")
            run(repo, "git", "add", ".")
            run(repo, "git", "commit", "-qm", "source A")
            source = run(repo, "git", "rev-parse", "HEAD")
            source_tree = run(repo, "git", "rev-parse", "HEAD^{tree}")
            new_path = (
                repo
                / "release"
                / "evidence"
                / "4663"
                / source
                / "release-run"
                / "run.log"
            )
            new_path.parent.mkdir(parents=True)
            new_path.write_text("all gates passed\n", encoding="utf-8")
            run(repo, "git", "add", ".")
            run(repo, "git", "commit", "-qm", "archive current evidence B")
            archive = run(repo, "git", "rev-parse", "HEAD")
            archive_tree = run(repo, "git", "rev-parse", "HEAD^{tree}")
            release_manifest = {
                "manifestType": "metf.phase0.release-verification",
                "subject": {"commit": archive, "tree": archive_tree, "clean": True},
                "evidence": [
                    {
                        "path": old_path.relative_to(repo).as_posix(),
                        "testedCommit": historical_source,
                        "archiveCommit": historical_archive,
                    },
                    {
                        "path": new_path.relative_to(repo).as_posix(),
                        "testedCommit": source,
                        "archiveCommit": archive,
                    },
                ],
                "runEvidence": [
                    {"path": "run.log", "sha256": hashlib.sha256(new_path.read_bytes()).hexdigest()}
                ],
            }
            _verify_source_archive_boundary(
                {
                    "sourceCommit": source,
                    "sourceTree": source_tree,
                    "evidenceArchiveCommit": archive,
                    "evidenceArchiveTree": archive_tree,
                },
                release_manifest,
                repo_root=repo,
            )

    def test_rejects_release_deployment_and_post_signature_tampering(self) -> None:
        mutations = []
        value = deepcopy(self.manifest)
        value["deployment"]["intentReceiptSha256"] = "f" * 64
        self.sign(value)
        mutations.append(value)
        value = deepcopy(self.manifest)
        value["release"]["releaseManifestSha256"] = "f" * 64
        self.sign(value)
        mutations.append(value)
        value = deepcopy(self.manifest)
        value["domain"]["productionUrl"] = "https://counterfeit.example"
        mutations.append(value)
        value = deepcopy(self.manifest)
        value["release"]["remoteRefCommit"] = self.source_commit
        self.sign(value)
        mutations.append(value)
        for value in mutations:
            with self.subTest(value=value):
                with self.assertRaises(FounderInputError):
                    self.validate(value)

    def test_rejects_invalid_or_replace_sentinels(self) -> None:
        for replacement in (
            "https://example.invalid/site",
            "REPLACE_WITH_PUBLIC_NAME",
        ):
            value = deepcopy(self.manifest)
            value["monitoring"]["alarmChannelReference"] = replacement
            self.sign(value)
            with self.subTest(replacement=replacement), self.assertRaises(FounderInputError):
                self.validate(value)

    def test_release_checks_drop_hostile_inherited_git_environment(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GIT_DIR": str(self.repo / "does-not-exist"),
                "GIT_WORK_TREE": str(self.repo / "does-not-exist"),
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "core.sshCommand",
                "GIT_CONFIG_VALUE_0": "false",
            },
        ):
            self.validate()

    def test_example_is_deliberately_invalid(self) -> None:
        example = json.loads(
            (ROOT / "config" / "founder-input.example.json").read_text(encoding="utf-8")
        )
        with self.assertRaises(JsonSchemaError):
            validate_json_schema(example, SCHEMA)

    def test_rejects_counterfeit_deployment_and_release_before_binding(self) -> None:
        with self.assertRaisesRegex(FounderInputError, "deployment receipt schema"):
            self.validate(real_deployment=True)
        with self.assertRaisesRegex(FounderInputError, "release manifest schema"):
            self.validate(real_release=True)


class JsonSchemaCombinatorTest(unittest.TestCase):
    def test_closed_validator_enforces_combinators_conditionals_and_datetime(self) -> None:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["kind", "value", "when"],
            "properties": {
                "kind": {"enum": ["live", "blocked"]},
                "value": {"oneOf": [{"const": 1}, {"const": 2}]},
                "when": {"type": "string", "format": "date-time"},
            },
            "allOf": [
                {
                    "if": {"properties": {"kind": {"const": "live"}}, "required": ["kind"]},
                    "then": {"properties": {"value": {"const": 1}}},
                    "else": {"properties": {"value": {"const": 2}}},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "schema.json"
            path.write_text(json.dumps(schema), encoding="utf-8")
            validate_json_schema(
                {"kind": "live", "value": 1, "when": "2026-07-10T12:00:00Z"}, path
            )
            for invalid in (
                {"kind": "live", "value": 2, "when": "2026-07-10T12:00:00Z"},
                {"kind": "blocked", "value": 1, "when": "2026-07-10T12:00:00Z"},
                {"kind": "live", "value": 1, "when": "not-a-date"},
            ):
                with self.assertRaises(JsonSchemaError):
                    validate_json_schema(invalid, path)

    def test_founder_path_runs_the_full_release_validator(self) -> None:
        from test_validate_manifest import ReleaseManifestTest

        fixture = ReleaseManifestTest("test_generates_and_validates_complete_git_bound_manifest")
        fixture.setUp()
        try:
            manifest = fixture.manifest()
            manifest_path = fixture.logs / "manifest.json"
            manifest_path.write_bytes(canonical(manifest))
            _validate_release_manifest_evidence(
                manifest,
                receipt_path=manifest_path,
                repo_root=fixture.root,
            )
            forged_command = deepcopy(manifest)
            forged_command["gates"][0]["command"] = ["true"]
            forged_command["manifestSha256"] = _manifest_digest(forged_command)
            with self.assertRaisesRegex(FounderInputError, "gate command"):
                _validate_release_manifest_evidence(
                    forged_command,
                    receipt_path=manifest_path,
                    repo_root=fixture.root,
                )
            forged_inventory = deepcopy(manifest)
            forged_inventory["runEvidence"].pop()
            forged_inventory["manifestSha256"] = _manifest_digest(forged_inventory)
            with self.assertRaisesRegex(FounderInputError, "runtime evidence inventory"):
                _validate_release_manifest_evidence(
                    forged_inventory,
                    receipt_path=manifest_path,
                    repo_root=fixture.root,
                )
            (fixture.root / "unrelated-dirty-file.txt").write_text("dirty\n", encoding="utf-8")
            with self.assertRaisesRegex(FounderInputError, "worktree is not clean"):
                _validate_release_manifest_evidence(
                    manifest,
                    receipt_path=manifest_path,
                    repo_root=fixture.root,
                )
            (fixture.root / "unrelated-dirty-file.txt").unlink()
            tampered = deepcopy(manifest)
            tampered["manifestSha256"] = "f" * 64
            with self.assertRaisesRegex(FounderInputError, "release manifest hash mismatch"):
                _validate_release_manifest_evidence(
                    tampered,
                    receipt_path=manifest_path,
                    repo_root=fixture.root,
                )
        finally:
            fixture.tearDown()


if __name__ == "__main__":
    unittest.main()
