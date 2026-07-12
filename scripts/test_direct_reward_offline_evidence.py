#!/usr/bin/env python3
"""Regression tests for the Direct Reward offline evidence bundle."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("direct_reward_offline_evidence.py")

REQUIRED_FIXTURE_FILES = {
    ".github/workflows/verify.yml": "name: Verify Direct Reward v1\n",
    "MASTERPLAN.md": "Direct Reward v1\n",
    "docs/reward-v1/ARCHITECTURE.md": "Direct Reward architecture\n",
    "docs/reward-v1/VERIFICATION.md": "Direct Reward verification\n",
    "LAUNCH-CHECKLIST.md": "Direct Reward checklist\n",
    "README.md": "Direct Reward v1\n",
    "AGENTS.md": "Direct Reward boundary\n",
    "reward-bot/package.json": "{}\n",
    "reward-bot/package-lock.json": "{}\n",
    "reward-bot/config/routes.mainnet.json": '{"chainId":4663,"routes":[]}\n',
    "contracts/direct-rewards/foundry.toml": "[profile.default]\n",
    "contracts/direct-rewards/src/DirectBatchPayout.sol": "contract DirectBatchPayout {}\n",
    "contracts/direct-rewards/out/DirectBatchPayout.sol/DirectBatchPayout.json":
        '{"bytecode":{"object":"0x6000"},"deployedBytecode":{"object":"0x6000"}}\n',
    "website/package.json": "{}\n",
    "website/package-lock.json": "{}\n",
    "website/dist/index.html": "<!doctype html><title>The Memes</title>\n",
    "website/dist/assets/app.js": "console.log('direct reward');\n",
}


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, check=False, capture_output=True, text=True)


def write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def make_repository(root: Path) -> str:
    write(root, ".gitignore", ".env\n")
    for relative, content in REQUIRED_FIXTURE_FILES.items():
        write(root, relative, content)
    commands = (
        ["git", "init", "--quiet"],
        ["git", "config", "user.name", "Evidence Test"],
        ["git", "config", "user.email", "evidence@example.invalid"],
        ["git", "add", "."],
        ["git", "commit", "--quiet", "-m", "fixture"],
    )
    for command in commands:
        result = run(command, root)
        if result.returncode != 0:
            raise AssertionError(result.stderr)
    return run(["git", "rev-parse", "HEAD"], root).stdout.strip()


def build(repo: Path, output: Path, commit: str) -> subprocess.CompletedProcess[str]:
    return run(
        [
            sys.executable,
            str(SCRIPT),
            "build",
            "--repo-root",
            str(repo),
            "--output-root",
            str(output),
            "--source-commit",
            commit,
        ],
        repo,
    )


class DirectRewardOfflineEvidenceTest(unittest.TestCase):
    def test_two_clean_runs_are_byte_identical_content_addressed_and_verifiable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            commit = make_repository(repo)
            first = build(repo, root / "first", commit)
            second = build(repo, root / "second", commit)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            first_result = json.loads(first.stdout)
            second_result = json.loads(second.stdout)
            self.assertEqual(first_result["bundleId"], second_result["bundleId"])
            bundle_hash = first_result["bundleId"].removeprefix("sha256:")
            first_bundle = root / "first" / bundle_hash
            second_bundle = root / "second" / bundle_hash
            self.assertEqual(
                sorted((path.relative_to(first_bundle), path.read_bytes()) for path in first_bundle.rglob("*") if path.is_file()),
                sorted((path.relative_to(second_bundle), path.read_bytes()) for path in second_bundle.rglob("*") if path.is_file()),
            )

            verified = run([sys.executable, str(SCRIPT), "verify", "--bundle", str(first_bundle)], repo)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            manifest = json.loads((first_bundle / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["scope"]["kind"], "repository-only")
            self.assertIn("mainnet-launch", manifest["scope"]["excludedClaims"])
            self.assertIn("legal-pass", manifest["scope"]["excludedClaims"])

    def test_dirty_source_and_tampered_bundle_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            commit = make_repository(repo)
            write(repo, "README.md", "dirty\n")
            dirty = build(repo, root / "dirty-output", commit)
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn("clean", dirty.stderr.lower())

            reset = run(["git", "restore", "README.md"], repo)
            self.assertEqual(reset.returncode, 0, reset.stderr)
            built = build(repo, root / "clean-output", commit)
            self.assertEqual(built.returncode, 0, built.stderr)
            bundle_hash = json.loads(built.stdout)["bundleId"].removeprefix("sha256:")
            bundle = root / "clean-output" / bundle_hash
            copied_readme = bundle / "artifacts" / "README.md"
            copied_readme.write_text("tampered\n", encoding="utf-8")
            verified = run([sys.executable, str(SCRIPT), "verify", "--bundle", str(bundle)], repo)
            self.assertNotEqual(verified.returncode, 0)
            self.assertIn("sha256", verified.stderr.lower())

    def test_ignored_secret_is_never_packaged_and_output_must_be_external(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            commit = make_repository(repo)
            write(repo, ".env", "PRIVATE_KEY=never-package-this\n")
            inside = build(repo, repo / "evidence", commit)
            self.assertNotEqual(inside.returncode, 0)
            self.assertIn("outside", inside.stderr.lower())

            outside = build(repo, root / "evidence", commit)
            self.assertEqual(outside.returncode, 0, outside.stderr)
            bundle_hash = json.loads(outside.stdout)["bundleId"].removeprefix("sha256:")
            bundle = root / "evidence" / bundle_hash
            files = [path.relative_to(bundle).as_posix() for path in bundle.rglob("*") if path.is_file()]
            self.assertFalse(any(".env" in path for path in files))
            self.assertNotIn(b"never-package-this", b"".join(path.read_bytes() for path in bundle.rglob("*") if path.is_file()))


if __name__ == "__main__":
    unittest.main()
