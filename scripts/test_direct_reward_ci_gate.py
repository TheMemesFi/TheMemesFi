#!/usr/bin/env python3
"""Regression tests for the deterministic Direct Reward CI boundary."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parent))

from direct_reward_ci_gate import ACTIVE_REPOSITORY_METADATA, REQUIRED_ACTIVE_FILES, collect_errors  # noqa: E402


DOCS = (
    "MASTERPLAN.md",
    "docs/reward-v1/ARCHITECTURE.md",
    "docs/reward-v1/VERIFICATION.md",
    "LAUNCH-CHECKLIST.md",
    "README.md",
    "AGENTS.md",
    "CONTRIBUTING.md",
)


def write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def valid_routes() -> dict[str, object]:
    venues = ["v2", *("v3" for _ in range(8)), "v4"]
    return {
        "schema": "thememes.direct-reward-routes.v1",
        "chainId": 4663,
        "routes": [
            {
                "slot": index,
                "token": f"0x{index + 1:040x}",
                "venue": venue,
            }
            for index, venue in enumerate(venues)
        ],
    }


def make_valid_repository(root: Path) -> None:
    for document in DOCS:
        write(root, document, "The Memes Direct Reward v1\n")

    write(root, "reward-bot/package.json", "{}\n")
    write(root, "reward-bot/package-lock.json", "{}\n")
    write(root, "reward-bot/config/routes.mainnet.json", json.dumps(valid_routes()))
    write(
        root,
        "contracts/direct-rewards/foundry.toml",
        '[profile.default]\nlibs = ["../lib/forge-std"]\n'
        'remappings = ["forge-std/=../lib/forge-std/src/"]\n',
    )
    write(root, "contracts/direct-rewards/src/DirectBatchPayout.sol", "contract DirectBatchPayout {}\n")
    write(root, "website/package.json", "{}\n")
    write(root, "website/src/App.tsx", "export function App() { return null; }\n")
    write(root, "website/index.html", "<title>The Memes</title>\n")
    write(root, "scripts/direct_reward_offline_evidence.py", "# offline evidence builder\n")
    write(root, "scripts/test_direct_reward_offline_evidence.py", "# offline evidence tests\n")
    for relative in REQUIRED_ACTIVE_FILES:
        path = root / relative
        if not path.exists():
            write(root, relative.as_posix(), "Direct Reward fixture\n")
    for relative in ACTIVE_REPOSITORY_METADATA:
        path = root / relative
        if not path.exists():
            write(root, relative.as_posix(), "Direct Reward fixture\n")
    write(
        root,
        "release/reward-v1/README.md",
        "Historical evidence; non-launchable; not an active release lane; cannot produce a PASS.\n",
    )

    current_workflow = """name: Verify Direct Reward v1
on: [push]
steps:
  - run: git submodule update --init -- contracts/lib/forge-std
  - run: python3 scripts/test_direct_reward_ci_gate.py
  - run: python3 scripts/direct_reward_ci_gate.py --repo-root .
  - working-directory: reward-bot
    run: npm ci && npm run verify
  - working-directory: contracts/direct-rewards
    run: forge fmt --check && forge build && forge test && forge lint && bash script/check-reproducible-build.sh
  - working-directory: website
    run: npm test && npm run build && npm run test:e2e
  - run: python3 scripts/test_direct_reward_offline_evidence.py
  - run: python3 scripts/direct_reward_offline_evidence.py build --repo-root . --output-root /tmp/evidence --source-commit "$GITHUB_SHA"
  - run: python3 scripts/direct_reward_offline_evidence.py verify --bundle /tmp/evidence/example
  - uses: actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a
    with:
      if-no-files-found: error
      include-hidden-files: true
# reward-bot/package-lock.json
"""
    write(root, ".github/workflows/verify.yml", current_workflow)


class DirectRewardCiGateTest(unittest.TestCase):
    def test_accepts_exact_direct_reward_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            self.assertEqual(collect_errors(root), [])

    def test_rejects_missing_document_marker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(root, "README.md", "old product\n")
            self.assertTrue(any("missing Direct Reward marker" in error for error in collect_errors(root)))

    def test_rejects_any_route_count_other_than_ten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            routes = valid_routes()
            routes["routes"] = routes["routes"][:-1]  # type: ignore[index]
            write(root, "reward-bot/config/routes.mainnet.json", json.dumps(routes))
            self.assertTrue(any("exactly 10 routes" in error for error in collect_errors(root)))

    def test_rejects_stale_website_story(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(root, "website/src/App.tsx", "export const stale = 'creator share via Merkle';\n")
            errors = collect_errors(root)
            self.assertTrue(any("stale creator share" in error for error in errors))
            self.assertTrue(any("stale Merkle" in error for error in errors))

    def test_rejects_any_historical_workflow_in_the_active_actions_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(
                root,
                ".github/workflows/verify-public-launch.yml",
                "name: old\non:\n  workflow_dispatch:\njobs: {}\n",
            )
            errors = collect_errors(root)
            self.assertTrue(any("historical workflow must not remain" in error for error in errors))

    def test_rejects_historical_gate_in_current_verify(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            workflow = (root / ".github/workflows/verify.yml").read_text(encoding="utf-8")
            write(root, ".github/workflows/verify.yml", workflow + "\n# scripts/noxa_ci_gate.py\n")
            self.assertTrue(any("historical" in error for error in collect_errors(root)))

    def test_rejects_ambiguous_historical_release_readme(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(root, "release/reward-v1/README.md", "Managed Reward v1 release boundary\n")
            self.assertTrue(any("non-launchable marker" in error for error in collect_errors(root)))

    def test_rejects_stale_active_repository_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(root, ".github/PULL_REQUEST_TEMPLATE.md", "Run the Noxa keeper tests and Merkle checks.\n")
            self.assertTrue(any("active repository metadata" in error for error in collect_errors(root)))

    def test_requires_the_live_alert_sink_and_complete_offline_rehearsal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            (root / "reward-bot/src/alert-sink.ts").unlink(missing_ok=True)
            (root / "reward-bot/tests/direct-reward-e2e.test.ts").unlink(missing_ok=True)
            errors = collect_errors(root)
            self.assertTrue(any("alert-sink.ts" in error for error in errors))
            self.assertTrue(any("direct-reward-e2e.test.ts" in error for error in errors))

    def test_rejects_shared_historical_foundry_library_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            write(
                root,
                "contracts/direct-rewards/foundry.toml",
                '[profile.default]\nlibs = ["../lib"]\n',
            )
            errors = collect_errors(root)
            self.assertTrue(any("isolated Foundry dependency boundary" in error for error in errors))

    def test_requires_content_addressed_offline_evidence_lane(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_valid_repository(root)
            (root / "scripts/direct_reward_offline_evidence.py").unlink()
            (root / "scripts/test_direct_reward_offline_evidence.py").unlink()
            workflow = (root / ".github/workflows/verify.yml").read_text(encoding="utf-8")
            write(
                root,
                ".github/workflows/verify.yml",
                "\n".join(
                    line
                    for line in workflow.splitlines()
                    if "direct_reward_offline_evidence.py" not in line
                    and "upload-artifact@" not in line
                    and "if-no-files-found:" not in line
                    and "include-hidden-files:" not in line
                )
                + "\n",
            )
            errors = collect_errors(root)
            self.assertTrue(any("direct_reward_offline_evidence.py" in error for error in errors))
            self.assertTrue(any("upload-artifact" in error for error in errors))
            self.assertTrue(any("include-hidden-files" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
