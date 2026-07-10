#!/usr/bin/env python3
"""Run every mETF release gate in fixed order and emit machine-readable evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
import xml.etree.ElementTree as ET

from hermetic_env import (
    HermeticEnvironmentError,
    bind_command,
    closed_environment,
)


ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_ROOT_TOKEN = "<EVIDENCE_ROOT>"
REQUIRED_GATE_IDS = (
    "dependencies",
    "solidity-format",
    "production-build-sizes",
    "static-analysis",
    "unit",
    "fuzz-10000",
    "invariants-500x128",
    "routes-fork-5",
    "scanner",
    "capacity",
    "website-unit",
    "website-build",
    "website-e2e",
    "public-copy",
)
FORK_TESTS = {
    "test_4663_v3RoundtripAtPinnedBlock",
    "test_ARROW_v2RoundtripAtPinnedBlock",
    "test_CASHCAT_v3RoundtripAtPinnedBlock",
    "test_DIH_v3RoundtripAtPinnedBlock",
    "test_MARIAN_v3RoundtripAtPinnedBlock",
}
INVARIANT_TESTS = {
    "invariant_requiredTransitionsAreNonVacuous",
    "invariant_metfSupplyHasNoPhantomOwners",
    "invariant_eachTokenHasExactOwnershipUnits",
    "invariant_bootstrapSupplyAndLockRemainLive",
}
INVARIANT_SELECTORS = {
    "claimSelected",
    "deferOneLeg",
    "donate",
    "healthyRedeem",
    "mint",
    "slash",
}
REQUIRED_FUZZ_TESTS = {
    "testFuzz_HostilePushRollsBackBadLegAndPaysFourHealthyLegs",
    "testFuzz_DonorCannotRecoverMoreThanItsProRataDonation",
    "testFuzz_expectedSeedConfigCannotBeReplacedByAnAuthenticallySignedValue",
    "testFuzz_expectedFounderNotionalCannotBeReplacedByAnAuthenticallySignedValue",
    "testFuzz_everyAcceptedAlignedRaiseHasExactFeeAndFiveDivisibleBudget",
    "testFuzz_everyMathematicallyExecutableSequenceRemainsExecutable",
    "testFuzz_minimumOutputConservativelyBoundsGenesisInventoryValue",
    "testFuzz_commonRaiseScalingPreservesRatioAndLargerRaiseCannotRaiseMinimum",
    "testFuzz_consistentRaiseScalingRaisesNavAndLowersMetfPerNativePrice",
    "testFuzz_executionCapsDonationsAndPreservesPriceOrientationAndLiquidityBounds",
    "testFuzz_negativeRebaseAndDeferredUnitsAreMonotonic",
    "testFuzz_lopsidedExcessDepositsUseBindingLegSharesAndExactPerLegValuation",
    "testFuzz_zeroRequiredExecutionFieldIsRejected",
    "testFuzz_zapInUsesExactFloorFeeAndNetSplit",
}

class ReleaseGateError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommandSpec:
    args: Tuple[str, ...]
    cwd: str = "."
    env: Mapping[str, str] = field(default_factory=dict)
    junit: bool = False
    exact_tests: Optional[Set[str]] = None
    validator: Optional[str] = None
    display_replacements: Tuple[Tuple[str, str], ...] = ()

    def _display_value(self, value: str) -> str:
        rendered = value
        for actual, replacement in self.display_replacements:
            if rendered == actual:
                rendered = replacement
                break
            prefix = actual + os.sep
            if rendered.startswith(prefix):
                rendered = replacement + "/" + rendered[len(prefix) :].replace(os.sep, "/")
                break
        return rendered

    @staticmethod
    def _quote(value: str) -> str:
        if value == EVIDENCE_ROOT_TOKEN or value.startswith(EVIDENCE_ROOT_TOKEN + "/"):
            return value
        return shlex.quote(value)

    def display(self) -> str:
        prefix = " ".join(
            "{}={}".format(key, self._quote(self._display_value(value)))
            for key, value in sorted(self.env.items())
        )
        command = " ".join(self._quote(self._display_value(part)) for part in self.args)
        rendered = "{} {}".format(prefix, command).strip()
        return "(cd {} && {})".format(shlex.quote(self.cwd), rendered) if self.cwd != "." else rendered


@dataclass(frozen=True)
class GateSpec:
    gate_id: str
    commands: Tuple[CommandSpec, ...]


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


def _command(
    *args: str,
    cwd: str = ".",
    env: Optional[Mapping[str, str]] = None,
    junit: bool = False,
    exact_tests: Optional[Set[str]] = None,
    validator: Optional[str] = None,
    display_replacements: Sequence[Tuple[str, str]] = (),
) -> CommandSpec:
    return CommandSpec(
        tuple(args),
        cwd,
        dict(env or {}),
        junit,
        exact_tests,
        validator,
        tuple(display_replacements),
    )


def build_gates(output_root: Path) -> Tuple[GateSpec, ...]:
    output_root = output_root.resolve()
    evidence_display = ((str(output_root), EVIDENCE_ROOT_TOKEN),)
    forge = "contracts"
    integration_files = (
        "test/integration/GenesisLaunch.t.sol",
        "test/integration/SeedRealVault.t.sol",
        "test/integration/SeedLockFinalize.t.sol",
        "test/integration/V4CanonicalPool.t.sol",
    )
    unit_commands = [
        _command(
            "forge", "test", "--force", "--match-path", "test/unit/*.t.sol", "--junit",
            cwd=forge, env={"FOUNDRY_PROFILE": "task5_unit"}, junit=True,
        ),
        _command(
            "forge", "test", "--force", "--match-path", "test/adversarial/*.t.sol",
            "--fuzz-runs", "256", "--junit",
            cwd=forge, env={"FOUNDRY_PROFILE": "task4_adversarial"}, junit=True,
        ),
    ]
    unit_commands.extend(
        _command(
            "forge", "test", "--force", "--match-path", path, "--junit",
            cwd=forge, env={"FOUNDRY_PROFILE": "task9_integration"}, junit=True,
        )
        for path in integration_files
    )
    unit_commands.append(
        _command(
            "forge", "test", "--force", "--match-contract", "DeploymentGraphIntegrationTest", "--junit",
            cwd=forge, env={"FOUNDRY_PROFILE": "task10_deployment"}, junit=True,
        )
    )
    playwright_install = ("npx", "playwright", "install", "chromium")
    if platform.system() == "Linux":
        playwright_install = ("npx", "playwright", "install", "--with-deps", "chromium")
    gates = (
        GateSpec(
            "dependencies",
            (
                _command("python3", "scripts/check_toolchain.py"),
                _command("python3", "scripts/validate_dependencies.py", "--lock", "dependencies.lock.json", "--root", "contracts/lib"),
                _command(
                    "python3", "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py", "-v"
                ),
            ),
        ),
        GateSpec("solidity-format", (_command("forge", "fmt", "--check", cwd=forge),)),
        GateSpec(
            "production-build-sizes",
            (
                _command("forge", "build", "--force", cwd=forge),
                _command("forge", "build", "--force", "--sizes", cwd=forge, env={"FOUNDRY_PROFILE": "task10_runtime"}),
            ),
        ),
        GateSpec(
            "static-analysis",
            (
                _command("python3", "scripts/check_release_profiles.py"),
                _command(
                    "forge", "lint", "src", "--severity", "high", "--deny", "warnings",
                    cwd=forge, env={"FOUNDRY_PROFILE": "task10_runtime"},
                ),
            ),
        ),
        GateSpec(
            "unit",
            tuple(unit_commands)
            + (
                _command(
                    "python3", "-m", "unittest", "discover", "-s", "contracts/script", "-p", "test_*.py", "-v",
                    env={"RUN_TASK10_ANVIL_E2E": "true"},
                ),
            ),
        ),
        GateSpec(
            "fuzz-10000",
            (
                _command(
                    "forge", "test", "--force", "--match-path", "test/unit/*.t.sol", "--match-test", "^testFuzz_", "--fuzz-runs", "10000", "--junit",
                    cwd=forge, env={"FOUNDRY_PROFILE": "task5_unit"}, junit=True,
                ),
                _command(
                    "forge", "test", "--force", "--match-path", "test/adversarial/*.t.sol", "--match-test", "^testFuzz_", "--fuzz-runs", "10000", "--junit",
                    cwd=forge, env={"FOUNDRY_PROFILE": "task4_adversarial"}, junit=True,
                ),
            ),
        ),
        GateSpec(
            "invariants-500x128",
            (
                _command(
                    "forge", "test", "--force", "--match-path", "test/invariant/*.t.sol", "-vv",
                    cwd=forge, env={"FOUNDRY_PROFILE": "task4_invariant"}, validator="invariant-metrics",
                ),
            ),
        ),
        GateSpec(
            "routes-fork-5",
            (
                _command(
                    "forge", "test", "--force", "--match-contract", "BasketRoutesForkTest", "--junit",
                    cwd=forge,
                    env={
                        "FOUNDRY_PROFILE": "routes_fork",
                        "RUN_FORK": "true",
                        "FORK_URL": "https://rpc.mainnet.chain.robinhood.com",
                    },
                    junit=True,
                    exact_tests=FORK_TESTS,
                ),
            ),
        ),
        GateSpec(
            "scanner",
            (
                _command(
                    "python3", "-m", "unittest", "discover", "-s", "scanner/tests", "-p", "test_*.py", "-v"
                ),
            ),
        ),
        GateSpec(
            "capacity",
            (
                _command("python3", "-m", "unittest", "scanner.tests.test_capacity", "-v"),
                _command(
                    "forge", "test", "--force", "--match-path", "test/integration/CapacitySimulation.t.sol", "--junit",
                    cwd=forge, env={"FOUNDRY_PROFILE": "task13_capacity"}, junit=True,
                ),
            ),
        ),
        GateSpec(
            "website-unit",
            (
                _command("npm", "ci", cwd="website"),
                _command("npm", "test", cwd="website"),
            ),
        ),
        GateSpec("website-build", (_command("npm", "run", "build", cwd="website"),)),
        GateSpec(
            "website-e2e",
            (
                _command(*playwright_install, cwd="website"),
                _command(
                    "npm", "run", "test:e2e", cwd="website",
                    env={"METF_E2E_EVIDENCE_DIR": str(output_root / "e2e")},
                    display_replacements=evidence_display,
                ),
                _command(
                    "python3", "scripts/validate_playwright_evidence.py", str(output_root / "e2e"),
                    display_replacements=evidence_display,
                ),
            ),
        ),
        GateSpec("public-copy", (_command("python3", "scripts/check_public_copy.py"),)),
    )
    if tuple(gate.gate_id for gate in gates) != REQUIRED_GATE_IDS:
        raise ReleaseGateError("internal release gate order is invalid")
    return gates


def parse_junit(raw: str, exact_tests: Optional[Set[str]] = None) -> Set[str]:
    try:
        root = ET.fromstring(raw.strip())
    except ET.ParseError as exc:
        raise ReleaseGateError("Foundry JUnit output is malformed") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise ReleaseGateError("Foundry JUnit root is not a test suite")
    cases = list(root.iter("testcase"))
    if not cases:
        raise ReleaseGateError("Foundry gate executed zero tests")
    ordered_names = [str(case.get("name", "")).split("(", 1)[0] for case in cases]
    names = set(ordered_names)
    if "" in names:
        raise ReleaseGateError("Foundry JUnit contains an empty test name")
    if list(root.iter("failure")) or list(root.iter("error")):
        raise ReleaseGateError("Foundry JUnit contains a failure or error")
    if list(root.iter("skipped")):
        raise ReleaseGateError("Foundry JUnit contains a skipped test")
    suite_test_total = 0
    suite_failure_total = 0
    suite_error_total = 0
    for suite in root.iter("testsuite"):
        try:
            tests = int(suite.get("tests", ""))
            disabled = int(suite.get("disabled", "0"))
            failures = int(suite.get("failures", "0"))
            errors = int(suite.get("errors", "0"))
        except (TypeError, ValueError) as exc:
            raise ReleaseGateError("Foundry JUnit suite counters are malformed") from exc
        direct_cases = list(suite.findall("testcase"))
        if min(tests, disabled, failures, errors) < 0 or tests != len(direct_cases):
            raise ReleaseGateError("Foundry JUnit suite counters are inconsistent")
        if disabled or failures or errors:
            raise ReleaseGateError("Foundry JUnit suite is skipped or failed")
        suite_test_total += tests
        suite_failure_total += failures
        suite_error_total += errors
    if suite_test_total != len(cases):
        raise ReleaseGateError("Foundry JUnit aggregate test count is inconsistent")
    if root.tag == "testsuites":
        try:
            root_tests = int(root.get("tests", ""))
            root_failures = int(root.get("failures", "0"))
            root_errors = int(root.get("errors", "0"))
        except (TypeError, ValueError) as exc:
            raise ReleaseGateError("Foundry JUnit aggregate counters are malformed") from exc
        if (
            min(root_tests, root_failures, root_errors) < 0
            or root_tests != suite_test_total
            or root_failures != suite_failure_total
            or root_errors != suite_error_total
        ):
            raise ReleaseGateError("Foundry JUnit aggregate counters are inconsistent")
    if exact_tests is not None and names != exact_tests:
        raise ReleaseGateError(
            "Foundry gate test set mismatch: expected {}, observed {}".format(sorted(exact_tests), sorted(names))
        )
    if exact_tests is not None and len(ordered_names) != len(names):
        raise ReleaseGateError("Foundry exact gate contains duplicate test cases")
    return names


def validate_invariant_metrics(raw: str) -> None:
    """Require the exact invariant suite and nonzero calls for every target selector."""

    normalized = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw)
    result_pattern = re.compile(
        r"^\[PASS\]\s+([A-Za-z0-9_]+)\(\)\s+"
        r"\(runs:\s*(\d+),\s*calls:\s*(\d+),\s*reverts:\s*(\d+)\)$",
        re.MULTILINE,
    )
    results = {
        name: (int(runs), int(calls), int(reverts))
        for name, runs, calls, reverts in result_pattern.findall(normalized)
    }
    if set(results) != INVARIANT_TESTS:
        raise ReleaseGateError(
            "invariant test set mismatch: expected {}, observed {}".format(
                sorted(INVARIANT_TESTS), sorted(results)
            )
        )
    for name, (runs, calls, reverts) in results.items():
        if runs != 500 or calls != 64_000 or reverts != 0:
            raise ReleaseGateError(
                "invariant {} has invalid metrics: runs={}, calls={}, reverts={}".format(
                    name, runs, calls, reverts
                )
            )

    selector_metrics: Dict[str, List[Tuple[int, int, int]]] = {}
    for line in normalized.splitlines():
        if "SystemInvariantHandler" not in line or "|" not in line:
            continue
        fields = [field.strip() for field in line.split("|")]
        fields = [field for field in fields if field]
        if len(fields) != 5 or fields[0] != "SystemInvariantHandler":
            continue
        selector = fields[1]
        try:
            metrics = (int(fields[2]), int(fields[3]), int(fields[4]))
        except ValueError:
            continue
        selector_metrics.setdefault(selector, []).append(metrics)
    if set(selector_metrics) != INVARIANT_SELECTORS:
        raise ReleaseGateError(
            "invariant selector set mismatch: expected {}, observed {}".format(
                sorted(INVARIANT_SELECTORS), sorted(selector_metrics)
            )
        )
    for selector, observations in selector_metrics.items():
        if any(calls <= 0 or reverts != 0 or discards != 0 for calls, reverts, discards in observations):
            raise ReleaseGateError("invariant selector {} was vacant or reverted".format(selector))


def command_environment(
    spec: CommandSpec,
    inherited: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Build the closed environment used by every release subprocess."""

    return closed_environment(spec.env, inherited)


def execute_command(spec: CommandSpec) -> CommandResult:
    environment = command_environment(spec)
    try:
        command = bind_command(spec.args, environment)
    except HermeticEnvironmentError as exc:
        raise ReleaseGateError(str(exc)) from exc
    result = subprocess.run(
        command,
        cwd=str(ROOT / spec.cwd),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return CommandResult(result.returncode, result.stdout, result.stderr)


def _clean_worktree() -> None:
    environment = closed_environment()
    try:
        command = bind_command(
            ("git", "status", "--porcelain=v1", "--untracked-files=all"),
            environment,
        )
    except HermeticEnvironmentError as exc:
        raise ReleaseGateError(str(exc)) from exc
    result = subprocess.run(
        command,
        cwd=str(ROOT),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0 or result.stdout.strip():
        raise ReleaseGateError("release gate requires a clean worktree")


def _write_summary(output_root: Path, summary: Mapping[str, object]) -> None:
    (output_root / "summary.json").write_text(
        json.dumps(summary, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def run_release(
    output_root: Path,
    *,
    runner: Callable[[CommandSpec], CommandResult] = execute_command,
    enforce_clean: bool = True,
) -> Dict[str, object]:
    output_root = output_root.resolve()
    try:
        output_root.relative_to(ROOT.resolve())
    except ValueError:
        pass
    else:
        raise ReleaseGateError("release evidence output must be outside the repository")
    output_root.mkdir(parents=True, exist_ok=True)
    logs = output_root / "logs"
    logs.mkdir()
    if enforce_clean:
        _clean_worktree()
    results: List[Dict[str, object]] = []
    fuzz_names: Set[str] = set()
    for gate in build_gates(output_root):
        log_parts: List[str] = []
        gate_names: Set[str] = set()
        try:
            for spec in gate.commands:
                result = runner(spec)
                log_parts.extend(
                    (
                        "$ " + spec.display(),
                        "[stdout]",
                        result.stdout,
                        "[stderr]",
                        result.stderr,
                        "[exit {}]".format(result.returncode),
                    )
                )
                if result.returncode != 0:
                    raise ReleaseGateError("command failed: {}".format(spec.display()))
                if spec.junit:
                    gate_names.update(parse_junit(result.stdout, spec.exact_tests))
                if spec.validator == "invariant-metrics":
                    validate_invariant_metrics(result.stdout)
            if gate.gate_id == "fuzz-10000":
                fuzz_names.update(gate_names)
                missing = REQUIRED_FUZZ_TESTS - fuzz_names
                if missing:
                    raise ReleaseGateError("required 10k fuzz tests are missing: {}".format(sorted(missing)))
        except ReleaseGateError as exc:
            log_parts.append("[gate failure] {}".format(exc))
            (logs / "{}.log".format(gate.gate_id)).write_text("\n".join(log_parts), encoding="utf-8")
            summary = {"status": "failed", "failedGate": gate.gate_id, "error": str(exc), "gates": results}
            _write_summary(output_root, summary)
            raise
        log_path = logs / "{}.log".format(gate.gate_id)
        log_path.write_text("\n".join(log_parts), encoding="utf-8")
        results.append(
            {
                "id": gate.gate_id,
                "status": "passed",
                "command": [spec.display() for spec in gate.commands],
                "logPath": "logs/{}.log".format(gate.gate_id),
            }
        )
        print("[PASS] {}".format(gate.gate_id), flush=True)
    gate_results = output_root / "gate-results.json"
    gate_results.write_text(json.dumps(results, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    manifest = output_root / "manifest.json"
    manifest_log = logs / "manifest.log"
    manifest_commands = (
        _command(
            "python3", "scripts/validate_manifest.py", "generate",
            "--root", str(ROOT), "--schema", str(ROOT / "release" / "manifest.schema.json"),
            "--gate-results", str(gate_results), "--logs-root", str(output_root), "--output", str(manifest),
        ),
        _command(
            "python3", "scripts/validate_manifest.py", "validate",
            "--root", str(ROOT), "--schema", str(ROOT / "release" / "manifest.schema.json"),
            "--manifest", str(manifest), "--logs-root", str(output_root),
        ),
    )
    log_parts = []
    for spec in manifest_commands:
        result = runner(spec)
        log_parts.extend(("$ " + spec.display(), result.stdout, result.stderr, "[exit {}]".format(result.returncode)))
        if result.returncode != 0:
            manifest_log.write_text("\n".join(log_parts), encoding="utf-8")
            summary = {"status": "failed", "failedGate": "manifest", "gates": results}
            _write_summary(output_root, summary)
            raise ReleaseGateError("manifest generation or validation failed")
    manifest_log.write_text("\n".join(log_parts), encoding="utf-8")
    if enforce_clean:
        _clean_worktree()
    manifest_value = json.loads(manifest.read_text(encoding="utf-8"))
    summary = {
        "status": "passed",
        "gates": results,
        "manifest": "manifest.json",
        "manifestSha256": manifest_value["manifestSha256"],
    }
    _write_summary(output_root, summary)
    print(json.dumps(summary, sort_keys=True))
    return summary


def main(argv: Optional[Iterable[str]] = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        print("release gate takes no arguments", file=sys.stderr)
        return 2
    configured = os.environ.get("METF_RELEASE_OUTPUT_DIR")
    output = Path(configured).expanduser() if configured else Path(tempfile.mkdtemp(prefix="metf-release-"))
    try:
        run_release(output)
    except (ReleaseGateError, OSError, ValueError, json.JSONDecodeError) as exc:
        print("release gate failed: {}".format(exc), file=sys.stderr)
        print("release evidence: {}".format(output.resolve()), file=sys.stderr)
        return 1
    print("release evidence: {}".format(output.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
