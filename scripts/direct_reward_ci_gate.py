#!/usr/bin/env python3
"""Fail closed unless CI exposes only the current Direct Reward v1 boundary.

This is deliberately a local, deterministic repository gate.  It performs no RPC,
chain, wallet, quote, or other network operation and cannot establish a launch PASS.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Iterable


DIRECT_REWARD_DOCUMENTS = (
    Path("MASTERPLAN.md"),
    Path("docs/reward-v1/ARCHITECTURE.md"),
    Path("docs/reward-v1/VERIFICATION.md"),
    Path("LAUNCH-CHECKLIST.md"),
    Path("README.md"),
    Path("AGENTS.md"),
    Path("CONTRIBUTING.md"),
)

REQUIRED_ACTIVE_FILES = (
    Path("reward-bot/package.json"),
    Path("reward-bot/package-lock.json"),
    Path("reward-bot/config/routes.mainnet.json"),
    Path("reward-bot/src/main.ts"),
    Path("reward-bot/src/alert-sink.ts"),
    Path("reward-bot/src/runtime-tasks.ts"),
    Path("reward-bot/src/runtime-ledger-store.ts"),
    Path("reward-bot/OPERATIONS.md"),
    Path("reward-bot/tests/direct-reward-e2e.test.ts"),
    Path("contracts/direct-rewards/foundry.toml"),
    Path("contracts/direct-rewards/src/DirectBatchPayout.sol"),
    Path("contracts/direct-rewards/test/integration/SevenHundredHolderDirectReward.t.sol"),
    Path("contracts/direct-rewards/script/check-reproducible-build.sh"),
    Path("scripts/direct_reward_offline_evidence.py"),
    Path("scripts/test_direct_reward_offline_evidence.py"),
    Path("docs/reward-v1/MONITORING-RUNBOOK.md"),
    Path("website/package.json"),
    Path("website/src/App.tsx"),
)

HISTORICAL_RELEASE_README = Path("release/reward-v1/README.md")
HISTORICAL_RELEASE_MARKERS = (
    "historical",
    "non-launchable",
    "not an active release lane",
    "cannot produce a pass",
)

ACTIVE_REPOSITORY_METADATA = (
    Path("CONTRIBUTING.md"),
    Path(".github/CODEOWNERS"),
    Path(".github/ISSUE_TEMPLATE/config.yml"),
    Path(".github/ISSUE_TEMPLATE/feature_request.yml"),
    Path(".github/PULL_REQUEST_TEMPLATE.md"),
    Path(".github/dependabot.yml"),
)

STALE_ACTIVE_METADATA_PATTERNS = (
    ("NOXA package", re.compile(r"(?:contracts/noxa-rewards|noxa-keeper)", re.IGNORECASE)),
    ("Merkle product", re.compile(r"\bmerkle\b", re.IGNORECASE)),
    ("keeper test", re.compile(r"\bkeeper tests?\b", re.IGNORECASE)),
    ("permanent old dust", re.compile(r"\bpermanent(?:ly)?\b[^\n]{0,80}\bdust\b", re.IGNORECASE)),
)

HISTORICAL_WORKFLOWS = (
    Path(".github/workflows/verify-public-launch.yml"),
    Path(".github/workflows/verify-reward-testnet.yml"),
)

CURRENT_WORKFLOW = Path(".github/workflows/verify.yml")
ROUTE_CONFIG = Path("reward-bot/config/routes.mainnet.json")
FOUNDRY_CONFIG = Path("contracts/direct-rewards/foundry.toml")
DIRECT_REWARD_REMAPPING = "forge-std/=../lib/forge-std/src/"
DIRECT_REWARD_LIBS = '["../lib/forge-std"]'

DIRECT_REWARD_MARKER = re.compile(r"\bdirect(?:\s*-\s*|\s+)reward\b", re.IGNORECASE)
DISABLED_WORKFLOW_TRIGGER = re.compile(r"(?m)^on:\s*\[\s*\]\s*(?:#.*)?$")
OLD_ACTIVE_MARKERS = (
    "noxa-reward-v1-rc",
    "noxa_ci_gate",
    "noxa_public_evidence_gate",
    "noxa_testnet_evidence_gate",
    "noxa-keeper",
    "contracts/noxa-rewards",
    "merklepushdistributor",
    "verify-release.sh",
    "reward_release_gate.py",
)

WEBSITE_STALE_PATTERNS = (
    ("NOXA", re.compile(r"\bnoxa\b", re.IGNORECASE)),
    ("Merkle", re.compile(r"\bmerkle\b", re.IGNORECASE)),
    ("creator share", re.compile(r"\bcreator(?:[-\s]+weth)?[-\s]+share\b", re.IGNORECASE)),
    ("FeeRouter", re.compile(r"\bfee[-\s]*router\b", re.IGNORECASE)),
    ("protocol share", re.compile(r"\bprotocol[-\s]+share\b", re.IGNORECASE)),
    ("root publisher", re.compile(r"\broot[-\s]+publisher\b", re.IGNORECASE)),
    ("published reward rounds", re.compile(r"\bpublished[-\s]+reward[-\s]+rounds\b", re.IGNORECASE)),
)

REQUIRED_WORKFLOW_MARKERS = (
    "scripts/direct_reward_ci_gate.py",
    "scripts/test_direct_reward_ci_gate.py",
    "reward-bot/package-lock.json",
    "git submodule update --init -- contracts/lib/forge-std",
    "working-directory: reward-bot",
    "npm run verify",
    "working-directory: contracts/direct-rewards",
    "forge fmt --check",
    "forge build",
    "forge test",
    "forge lint",
    "bash script/check-reproducible-build.sh",
    "working-directory: website",
    "npm test",
    "npm run build",
    "npm run test:e2e",
    "python3 scripts/test_direct_reward_offline_evidence.py",
    "python3 scripts/direct_reward_offline_evidence.py build",
    "python3 scripts/direct_reward_offline_evidence.py verify",
    "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
    "if-no-files-found: error",
    "include-hidden-files: true",
)


def _read_text(root: Path, relative: Path, errors: list[str]) -> str | None:
    path = root / relative
    if not path.is_file():
        errors.append(f"missing required file: {relative.as_posix()}")
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        errors.append(f"cannot read {relative.as_posix()}: {exc}")
        return None


def _website_public_paths(root: Path) -> Iterable[Path]:
    for relative in (Path("website/index.html"), Path("website/README.md"), Path("website/DESIGN-SPEC.md")):
        if (root / relative).is_file():
            yield relative

    source = root / "website/src"
    if source.is_dir():
        for path in sorted(source.rglob("*")):
            if path.is_file() and path.suffix.lower() in {".ts", ".tsx", ".html", ".md"}:
                yield path.relative_to(root)


def _check_documents(root: Path, errors: list[str]) -> None:
    for relative in DIRECT_REWARD_DOCUMENTS:
        text = _read_text(root, relative, errors)
        if text is not None and DIRECT_REWARD_MARKER.search(text) is None:
            errors.append(f"missing Direct Reward marker: {relative.as_posix()}")


def _check_active_files(root: Path, errors: list[str]) -> None:
    for relative in REQUIRED_ACTIVE_FILES:
        if not (root / relative).is_file():
            errors.append(f"missing active Direct Reward file: {relative.as_posix()}")


def _check_foundry_dependency_boundary(root: Path, errors: list[str]) -> None:
    text = _read_text(root, FOUNDRY_CONFIG, errors)
    if text is None:
        return
    libs = re.search(r"(?m)^\s*libs\s*=\s*([^#\r\n]+)", text)
    if libs is None or libs.group(1).strip() != DIRECT_REWARD_LIBS or DIRECT_REWARD_REMAPPING not in text:
        errors.append(
            "Direct Reward must use an isolated Foundry dependency boundary with only pinned forge-std"
        )


def _check_routes(root: Path, errors: list[str]) -> None:
    text = _read_text(root, ROUTE_CONFIG, errors)
    if text is None:
        return

    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"invalid route config JSON: {exc}")
        return

    if not isinstance(document, dict):
        errors.append("route config root must be an object")
        return

    if document.get("schema") != "thememes.direct-reward-routes.v1":
        errors.append("route config must use thememes.direct-reward-routes.v1")
    if document.get("chainId") != 4663:
        errors.append("route config must bind Robinhood Mainnet chainId 4663")

    routes = document.get("routes")
    if not isinstance(routes, list):
        errors.append("route config routes must be an array")
        return
    if len(routes) != 10:
        errors.append(f"route config must contain exactly 10 routes, found {len(routes)}")
        return

    slots: list[int] = []
    tokens: list[str] = []
    venues: list[str] = []
    for index, route in enumerate(routes):
        if not isinstance(route, dict):
            errors.append(f"route {index} must be an object")
            continue
        slot = route.get("slot")
        token = route.get("token")
        venue = route.get("venue")
        if not isinstance(slot, int):
            errors.append(f"route {index} has no integer slot")
        else:
            slots.append(slot)
        if not isinstance(token, str) or re.fullmatch(r"0x[0-9a-fA-F]{40}", token) is None:
            errors.append(f"route {index} has no valid token address")
        else:
            tokens.append(token.lower())
        if venue not in {"v2", "v3", "v4"}:
            errors.append(f"route {index} has unsupported venue {venue!r}")
        else:
            venues.append(venue)

    if sorted(slots) != list(range(10)):
        errors.append("route slots must be exactly 0 through 9")
    if len(tokens) != 10 or len(set(tokens)) != 10:
        errors.append("route token addresses must be ten unique addresses")
    if sorted(venues) != sorted(["v2", *("v3" for _ in range(8)), "v4"]):
        errors.append("route venues must be exactly one v2, eight v3, and one v4")


def _check_website(root: Path, errors: list[str]) -> None:
    for relative in _website_public_paths(root):
        text = _read_text(root, relative, errors)
        if text is None:
            continue
        for label, expression in WEBSITE_STALE_PATTERNS:
            if expression.search(text):
                errors.append(f"stale {label} copy in public website surface: {relative.as_posix()}")


def _check_workflows(root: Path, errors: list[str]) -> None:
    current = _read_text(root, CURRENT_WORKFLOW, errors)
    if current is not None:
        if DISABLED_WORKFLOW_TRIGGER.search(current):
            errors.append("the current Direct Reward verify workflow must remain active")
        lowered = current.lower()
        for marker in REQUIRED_WORKFLOW_MARKERS:
            if marker.lower() not in lowered:
                errors.append(f"current verify workflow is missing: {marker}")
        for marker in OLD_ACTIVE_MARKERS:
            if marker in lowered:
                errors.append(f"historical gate remains active in current verify workflow: {marker}")
        if re.search(r"(?im)^\s*submodules:\s*(?:true|recursive)\s*$", current):
            errors.append("current workflow must not initialize every historical submodule")

    for relative in HISTORICAL_WORKFLOWS:
        if (root / relative).exists():
            errors.append(
                f"historical workflow must not remain under .github/workflows: {relative.as_posix()}"
            )

    workflow_directory = root / ".github/workflows"
    if workflow_directory.is_dir():
        for path in sorted(workflow_directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in {".yml", ".yaml"}:
                continue
            text = path.read_text(encoding="utf-8")
            if DISABLED_WORKFLOW_TRIGGER.search(text):
                continue
            lowered = text.lower()
            for marker in OLD_ACTIVE_MARKERS:
                if marker in lowered:
                    relative = path.relative_to(root).as_posix()
                    errors.append(f"historical marker {marker} is active in {relative}")


def _check_historical_release_boundary(root: Path, errors: list[str]) -> None:
    text = _read_text(root, HISTORICAL_RELEASE_README, errors)
    if text is None:
        return
    lowered = text.lower()
    for marker in HISTORICAL_RELEASE_MARKERS:
        if marker not in lowered:
            errors.append(f"historical release README is missing non-launchable marker: {marker}")


def _check_active_repository_metadata(root: Path, errors: list[str]) -> None:
    for relative in ACTIVE_REPOSITORY_METADATA:
        text = _read_text(root, relative, errors)
        if text is None:
            continue
        for label, expression in STALE_ACTIVE_METADATA_PATTERNS:
            if expression.search(text):
                errors.append(f"stale {label} reference in active repository metadata: {relative.as_posix()}")


def collect_errors(repo_root: Path) -> list[str]:
    root = repo_root.resolve()
    errors: list[str] = []
    _check_documents(root, errors)
    _check_active_files(root, errors)
    _check_foundry_dependency_boundary(root, errors)
    _check_routes(root, errors)
    _check_website(root, errors)
    _check_workflows(root, errors)
    _check_historical_release_boundary(root, errors)
    _check_active_repository_metadata(root, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    errors = collect_errors(args.repo_root)
    if errors:
        print("Direct Reward CI boundary: FAIL", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print("Direct Reward CI boundary: PASS (repository-only; no launch or live-chain claim)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
