#!/usr/bin/env python3

from __future__ import annotations

from copy import deepcopy
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from validate_manifest import (
    ManifestError,
    REQUIRED_GATE_IDS,
    _run,
    gate_specification,
    generate_manifest,
    validate_manifest,
)
from test_validate_playwright_evidence import build_valid_playwright_fixture


SCHEMA = Path(__file__).resolve().parents[1] / "release" / "manifest.schema.json"
DEPENDENCY_NAMES = (
    "forge-std",
    "openzeppelin-contracts",
    "solady",
    "v4-core",
    "v4-periphery",
    "solmate",
    "uniswap-hooks",
)


def run(root: Path, *args: str) -> str:
    return subprocess.run(
        args,
        cwd=str(root),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ).stdout.strip()


class ReleaseManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.root = base / "repo"
        self.logs = base / "logs"
        self.logs.mkdir()
        self.root.mkdir()
        run(self.root, "git", "init", "-q")
        run(self.root, "git", "config", "user.email", "release@example.invalid")
        run(self.root, "git", "config", "user.name", "release test")
        (self.root / "release").mkdir()
        (self.root / "release" / "manifest.schema.json").write_bytes(SCHEMA.read_bytes())
        (self.root / "product.txt").write_text("source\n", encoding="utf-8")
        (self.root / "dependencies.lock.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "dependencies": [
                        {
                            "name": name,
                            "repository": "https://example.invalid/{}.git".format(name),
                            "commit": "{:040x}".format(index + 1),
                            "localPath": "contracts/lib/{}".format(name),
                        }
                        for index, name in enumerate(DEPENDENCY_NAMES)
                    ],
                }
            ) + "\n",
            encoding="utf-8",
        )
        run(self.root, "git", "add", ".")
        run(self.root, "git", "commit", "-qm", "tested source")
        self.tested_commit = run(self.root, "git", "rev-parse", "HEAD")

        evidence = self.root / "release" / "evidence" / "46630" / self.tested_commit / "browser" / "result.txt"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("passed\n", encoding="utf-8")
        run(self.root, "git", "add", ".")
        run(self.root, "git", "commit", "-qm", "archive evidence")
        self.archive_commit = run(self.root, "git", "rev-parse", "HEAD")

        self.gate_results = base / "gate-results.json"
        build_valid_playwright_fixture(self.logs / "e2e")
        gates = []
        for expected in gate_specification(self.logs):
            gate_id = expected["id"]
            log_path = "{}.log".format(gate_id)
            (self.logs / log_path).write_text("{} passed\n".format(gate_id), encoding="utf-8")
            gates.append(
                {
                    "id": gate_id,
                    "status": "passed",
                    "command": expected["command"],
                    "logPath": log_path,
                }
            )
        self.gate_results.write_text(json.dumps(gates), encoding="utf-8")
        self.schema = self.root / "release" / "manifest.schema.json"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def manifest(self) -> dict:
        return generate_manifest(self.root, self.schema, self.gate_results, self.logs)

    def resign(self, manifest: dict) -> None:
        from validate_manifest import _manifest_digest

        manifest["manifestSha256"] = _manifest_digest(manifest)

    def test_generates_and_validates_complete_git_bound_manifest(self) -> None:
        manifest = self.manifest()
        self.assertEqual(manifest["subject"]["commit"], self.archive_commit)
        self.assertEqual(len(manifest["gates"]), 14)
        self.assertEqual(len(manifest["evidence"]), 1)
        self.assertEqual(len(manifest["runEvidence"]), 68)
        self.assertEqual([item["name"] for item in manifest["dependencies"]], list(DEPENDENCY_NAMES))
        self.assertEqual(manifest["toolchain"]["foundryCommit"], "4072e48705af9d93e3c0f6e29e93b5e9a40caed8")
        self.assertEqual(manifest["evidence"][0]["testedCommit"], self.tested_commit)
        self.assertEqual(manifest["evidence"][0]["archiveCommit"], self.archive_commit)
        validate_manifest(manifest, self.root, self.schema, self.logs)

    def test_direct_git_checks_drop_hostile_inherited_environment(self) -> None:
        hostile = {
            "GIT_CONFIG_GLOBAL": "/attacker/gitconfig",
            "GIT_CONFIG_SYSTEM": "/attacker/system-gitconfig",
            "LD_PRELOAD": "/attacker/library.so",
            "PYTHONPATH": "/attacker/python",
        }
        completed = subprocess.CompletedProcess(
            args=("git", "rev-parse", "HEAD"),
            returncode=0,
            stdout="a" * 40 + "\n",
            stderr="",
        )
        with mock.patch.dict(os.environ, hostile, clear=False), mock.patch(
            "validate_manifest.subprocess.run", return_value=completed
        ) as invoked:
            self.assertEqual(_run(self.root, "git", "rev-parse", "HEAD"), "a" * 40 + "\n")
        environment = invoked.call_args.kwargs["env"]
        self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(environment["GIT_CONFIG_SYSTEM"], os.devnull)
        self.assertEqual(environment["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertNotEqual(environment["HOME"], os.environ.get("HOME"))
        for key in ("LD_PRELOAD", "PYTHONPATH"):
            self.assertNotIn(key, environment)

    def test_rejects_manifest_or_artifact_hash_tampering(self) -> None:
        manifest = self.manifest()
        tampered = deepcopy(manifest)
        tampered["toolchain"]["node"] = "0.0.0"
        with self.assertRaisesRegex(ManifestError, "const mismatch|hash mismatch"):
            validate_manifest(tampered, self.root, self.schema, self.logs)

        tampered = deepcopy(manifest)
        tampered["artifacts"][0]["sha256"] = "00" * 32
        self.resign(tampered)
        with self.assertRaisesRegex(ManifestError, "artifact hash mismatch"):
            validate_manifest(tampered, self.root, self.schema, self.logs)

        tampered = deepcopy(manifest)
        tampered["dependencies"][0]["commit"] = "f" * 40
        self.resign(tampered)
        with self.assertRaisesRegex(ManifestError, "dependency lock mismatch"):
            validate_manifest(tampered, self.root, self.schema, self.logs)

    def test_rejects_missing_reordered_or_skipped_gate(self) -> None:
        original = json.loads(self.gate_results.read_text())
        for mutation in (original[:-1], list(reversed(original)), [dict(item, status="skipped") for item in original]):
            with self.subTest(mutation=mutation[0].get("status") if mutation else "missing"):
                self.gate_results.write_text(json.dumps(mutation), encoding="utf-8")
                with self.assertRaises(ManifestError):
                    self.manifest()

    def test_rejects_noop_gate_commands_even_with_resigned_manifest(self) -> None:
        manifest = self.manifest()
        tampered = deepcopy(manifest)
        tampered["gates"][0]["command"] = ["true"]
        self.resign(tampered)
        with self.assertRaisesRegex(ManifestError, "command contract mismatch"):
            validate_manifest(tampered, self.root, self.schema, self.logs)

    def test_rejects_gate_log_tampering(self) -> None:
        manifest = self.manifest()
        (self.logs / "unit.log").write_text("forged\n", encoding="utf-8")
        with self.assertRaisesRegex(ManifestError, "gate log hash mismatch"):
            validate_manifest(manifest, self.root, self.schema, self.logs)

    def test_rejects_deleted_added_or_replaced_runtime_evidence(self) -> None:
        for mutation in ("replace", "delete", "add"):
            with self.subTest(mutation=mutation):
                manifest = self.manifest()
                path = self.logs / "unit.log"
                if mutation == "replace":
                    path.write_text("forged\n", encoding="utf-8")
                elif mutation == "delete":
                    path.unlink()
                else:
                    (self.logs / "extra.png").write_bytes(b"unexpected")
                with self.assertRaises(ManifestError):
                    validate_manifest(manifest, self.root, self.schema, self.logs)
                if mutation != "add":
                    path.write_text("unit passed\n", encoding="utf-8")
                else:
                    (self.logs / "extra.png").unlink()

    def test_rejects_evidence_outside_declared_commit_or_archive(self) -> None:
        manifest = self.manifest()
        tampered = deepcopy(manifest)
        tampered["evidence"][0]["testedCommit"] = self.archive_commit
        self.resign(tampered)
        with self.assertRaisesRegex(ManifestError, "path provenance"):
            validate_manifest(tampered, self.root, self.schema, self.logs)

        tampered = deepcopy(manifest)
        tampered["evidence"][0]["archiveCommit"] = self.tested_commit
        self.resign(tampered)
        with self.assertRaises(ManifestError):
            validate_manifest(tampered, self.root, self.schema, self.logs)

    def test_rejects_dirty_or_untracked_subject(self) -> None:
        manifest = self.manifest()
        (self.root / "untracked.txt").write_text("dirty\n", encoding="utf-8")
        with self.assertRaisesRegex(ManifestError, "not clean"):
            validate_manifest(manifest, self.root, self.schema, self.logs)


if __name__ == "__main__":
    unittest.main()
