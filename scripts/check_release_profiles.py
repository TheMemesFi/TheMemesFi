#!/usr/bin/env python3
"""Verify release-critical Foundry profiles and non-vacuous invariant source."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict


ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "contracts"


class ProfileError(ValueError):
    pass


def _profile(name: str) -> Dict[str, Any]:
    environment = os.environ.copy()
    environment["FOUNDRY_PROFILE"] = name
    try:
        raw = subprocess.run(
            ("forge", "config", "--json"),
            cwd=str(CONTRACTS),
            env=environment,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout
        value = json.loads(raw)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise ProfileError("cannot read Foundry profile {}".format(name)) from exc
    if not isinstance(value, dict):
        raise ProfileError("Foundry profile {} is not an object".format(name))
    return value


def validate_profiles(profiles: Dict[str, Dict[str, Any]], invariant_source: str) -> None:
    default = profiles["default"]
    runtime = profiles["task10_runtime"]
    fuzz = profiles["task4_adversarial"]
    invariant = profiles["task4_invariant"]
    if (
        default.get("solc") != "0.8.26"
        or default.get("evm_version") != "cancun"
        or default.get("optimizer") is not True
        or default.get("optimizer_runs") != 200
        or default.get("via_ir") is not True
    ):
        raise ProfileError("default whole-repository build profile is not pinned")
    if (
        runtime.get("solc") != "0.8.26"
        or runtime.get("evm_version") != "cancun"
        or runtime.get("optimizer") is not True
        or runtime.get("optimizer_runs") != 200
        or runtime.get("via_ir") is not False
        or runtime.get("src") != "src"
    ):
        raise ProfileError("standard production-runtime profile is not pinned")
    fuzz_policy = fuzz.get("fuzz")
    if not isinstance(fuzz_policy, dict) or fuzz_policy.get("runs") != 10_000 or fuzz_policy.get("fail_on_revert") is not True:
        raise ProfileError("adversarial fuzz profile is below 10,000 fail-on-revert cases")
    invariant_policy = invariant.get("invariant")
    if (
        not isinstance(invariant_policy, dict)
        or invariant_policy.get("runs") != 500
        or invariant_policy.get("depth") != 128
        or invariant_policy.get("fail_on_revert") is not True
        or invariant_policy.get("show_metrics") is not True
    ):
        raise ProfileError("invariant profile is below 500 runs x depth 128")
    required_fragments = (
        "function invariant_requiredTransitionsAreNonVacuous()",
        "targetSelector(FuzzSelector({addr: address(handler), selectors: selectors}))",
        "selectors = new bytes4[](6)",
        "assertGt(metf.totalSupply(), 0)",
        "assertGt(handler.successfulBootstrap(), 0)",
        "assertGt(handler.successfulMint(), 0)",
        "assertGt(handler.successfulRedeem(), 0)",
        "assertGt(handler.deferredClaim(), 0)",
        "assertGt(handler.paidClaim(), 0)",
        "assertGt(handler.fourHealthyPaid(), 0)",
        "assertGt(handler.selectedUnitClaim(), 0)",
        "assertGt(handler.successfulRateChecks(), 0)",
        "assertGt(handler.successfulFeeCollection(), 0)",
        "assertGt(handler.successfulFeeFlush(), 0)",
    )
    if any(fragment not in invariant_source for fragment in required_fragments):
        raise ProfileError("invariant harness lost its explicit non-vacuity contract")


def main() -> int:
    try:
        profiles = {
            name: _profile(name)
            for name in ("default", "task10_runtime", "task4_adversarial", "task4_invariant")
        }
        source_path = CONTRACTS / "test" / "invariant" / "SystemInvariant.t.sol"
        if source_path.is_symlink() or not source_path.is_file():
            raise ProfileError("invariant source is missing or symlinked")
        validate_profiles(profiles, source_path.read_text(encoding="utf-8"))
    except (ProfileError, OSError, UnicodeDecodeError) as exc:
        print("release profile check failed: {}".format(exc), file=sys.stderr)
        return 1
    print("release profiles passed: standard runtime, 10k fuzz, 500x128 invariants")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
