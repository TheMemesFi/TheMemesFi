#!/usr/bin/env python3

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from check_release_profiles import ProfileError, validate_profiles
from check_toolchain import EXPECTED, ToolchainError, validate_toolchain
from release_gate import (
    CommandSpec,
    CommandResult,
    EVIDENCE_ROOT_TOKEN,
    FORK_TESTS,
    INVARIANT_SELECTORS,
    INVARIANT_TESTS,
    REQUIRED_FUZZ_TESTS,
    REQUIRED_GATE_IDS,
    ReleaseGateError,
    _clean_worktree,
    build_gates,
    command_environment,
    execute_command,
    parse_junit,
    run_release,
    validate_invariant_metrics,
)


ROOT = Path(__file__).resolve().parent.parent


def junit(names, *, skipped=False, failed=False):
    cases = []
    for name in names:
        child = "<skipped/>" if skipped else "<failure/>" if failed else ""
        cases.append('<testcase name="{}()">{}</testcase>'.format(name, child))
    return '<testsuites tests="{}" failures="{}" errors="0"><testsuite tests="{}" disabled="{}" failures="{}" errors="0">{}</testsuite></testsuites>'.format(
        len(names), len(names) if failed else 0, len(names), len(names) if skipped else 0,
        len(names) if failed else 0, "".join(cases)
    )


def invariant_output(*, vacant_selector=None, runs=500, calls=64_000, reverts=0):
    lines = [
        "[PASS] {}() (runs: {}, calls: {}, reverts: {})".format(name, runs, calls, reverts)
        for name in sorted(INVARIANT_TESTS)
    ]
    for selector in sorted(INVARIANT_SELECTORS):
        selector_calls = 0 if selector == vacant_selector else 10_000
        lines.append(
            "| SystemInvariantHandler | {} | {} | 0 | 0 |".format(selector, selector_calls)
        )
    return "\n".join(lines)


class VerifyReleaseDispatcherTest(unittest.TestCase):
    @staticmethod
    def _passing_result(spec) -> CommandResult:
        if spec.validator == "invariant-metrics":
            return CommandResult(0, invariant_output(), "")
        if spec.junit:
            names = spec.exact_tests if spec.exact_tests is not None else REQUIRED_FUZZ_TESTS
            return CommandResult(0, junit(names), "")
        return CommandResult(0, "ok\n", "")

    def test_shell_dispatcher_has_one_fail_closed_entrypoint(self) -> None:
        result = subprocess.run(
            ("bash", "-n", str(ROOT / "scripts" / "verify-release.sh")),
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        source = (ROOT / "scripts" / "verify-release.sh").read_text(encoding="utf-8")
        self.assertIn('exec python3 scripts/release_gate.py "$@"', source)

    def test_gate_order_and_hard_parameters_are_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            evidence_root = Path(temporary).resolve()
            gates = build_gates(evidence_root)
            rendered = "\n".join(
                command.display() for gate in gates for command in gate.commands
            )
        self.assertEqual(tuple(gate.gate_id for gate in gates), REQUIRED_GATE_IDS)
        self.assertIn("--fuzz-runs 10000", rendered)
        self.assertIn("FOUNDRY_PROFILE=task4_invariant", rendered)
        self.assertIn("RUN_FORK=true", rendered)
        self.assertIn("RUN_TASK10_ANVIL_E2E=true", rendered)
        self.assertIn("BasketRoutesForkTest", rendered)
        self.assertIn("unittest discover -s scanner/tests -p 'test_*.py' -v", rendered)
        self.assertIn("unittest discover -s contracts/script -p 'test_*.py' -v", rendered)
        self.assertIn("unittest discover -s scripts -p 'test_*.py' -v", rendered)
        self.assertIn("scripts/validate_playwright_evidence.py", rendered)
        self.assertNotIn("release/predeploy-reserve-request.json", rendered)
        self.assertNotIn("--no-match-test", rendered)
        self.assertNotIn("--skip", rendered)
        self.assertIn(EVIDENCE_ROOT_TOKEN + "/e2e", rendered)
        self.assertNotIn(str(evidence_root), rendered)

    def test_subprocess_environment_rejects_hostile_inherited_overrides(self) -> None:
        hostile = {
            "PATH": "/pinned/bin",
            "HOME": "/safe/home",
            "LC_CTYPE": "UTF-8",
            "FOUNDRY_SOLC": "/tmp/evil-solc",
            "FOUNDRY_CONFIG": "/tmp/evil-foundry.toml",
            "FOUNDRY_PROFILE": "evil",
            "DAPP_TEST_NUMBER": "1",
            "ETH_RPC_URL": "https://attacker.invalid",
            "FORK_URL": "https://attacker.invalid",
            "NPM_CONFIG_USERCONFIG": "/tmp/evil-npmrc",
            "PYTHONPATH": "/tmp/evil-python",
            "GIT_CONFIG_GLOBAL": "/tmp/evil-gitconfig",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak",
        }
        spec = CommandSpec(
            ("forge", "test"),
            env={"FOUNDRY_PROFILE": "task4_invariant", "FORK_URL": "https://rpc.example.invalid"},
        )
        environment = command_environment(spec, hostile)
        self.assertEqual(environment["PATH"], "/pinned/bin")
        self.assertNotEqual(environment["HOME"], "/safe/home")
        self.assertTrue(Path(environment["HOME"]).is_dir())
        self.assertNotIn("LC_CTYPE", environment)
        self.assertEqual(environment["FOUNDRY_PROFILE"], "task4_invariant")
        self.assertEqual(environment["FORK_URL"], "https://rpc.example.invalid")
        self.assertEqual(environment["CI"], "1")
        self.assertTrue(
            Path(environment["NPM_CONFIG_USERCONFIG"]).is_relative_to(
                Path(environment["HOME"])
            )
        )
        self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)
        for forbidden in (
            "FOUNDRY_SOLC",
            "FOUNDRY_CONFIG",
            "DAPP_TEST_NUMBER",
            "ETH_RPC_URL",
            "PYTHONPATH",
            "AWS_SECRET_ACCESS_KEY",
        ):
            self.assertNotIn(forbidden, environment)

        completed = subprocess.CompletedProcess(spec.args, 0, stdout="ok", stderr="")
        with patch.dict("release_gate.os.environ", hostile, clear=True), patch(
            "release_gate.bind_command",
            return_value=("/pinned/bin/forge", "test"),
        ) as bind, patch(
            "release_gate.subprocess.run", return_value=completed
        ) as run:
            execute_command(spec)
        self.assertEqual(run.call_args.args[0][0], "/pinned/bin/forge")
        bind.assert_called_once()
        nested_environment = run.call_args.kwargs["env"]
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", nested_environment)
        self.assertNotIn("FOUNDRY_SOLC", nested_environment)
        self.assertEqual(nested_environment["FOUNDRY_PROFILE"], "task4_invariant")

    def test_clean_worktree_git_uses_closed_environment_and_absolute_binding(self) -> None:
        completed = subprocess.CompletedProcess(
            ("/usr/bin/git", "status"), 0, stdout="", stderr=""
        )
        with patch(
            "release_gate.bind_command",
            return_value=(
                "/usr/bin/git",
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ),
        ), patch("release_gate.subprocess.run", return_value=completed) as run:
            _clean_worktree()
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/git")
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(environment["GIT_CONFIG_SYSTEM"], os.devnull)
        self.assertNotEqual(environment["HOME"], os.environ.get("HOME"))

    def test_junit_requires_nonzero_unskipped_exact_test_set(self) -> None:
        self.assertEqual(parse_junit(junit(FORK_TESTS), FORK_TESTS), FORK_TESTS)
        for raw in (junit([]), junit(FORK_TESTS, skipped=True), junit(FORK_TESTS, failed=True)):
            with self.assertRaises(ReleaseGateError):
                parse_junit(raw, FORK_TESTS)
        with self.assertRaisesRegex(ReleaseGateError, "test set mismatch"):
            parse_junit(junit({"one"}), FORK_TESTS)
        duplicate = junit(
            list(FORK_TESTS) + ["test_CASHCAT_v3RoundtripAtPinnedBlock"]
        )
        with self.assertRaisesRegex(ReleaseGateError, "duplicate"):
            parse_junit(duplicate, FORK_TESTS)
        with self.assertRaisesRegex(ReleaseGateError, "counters are malformed"):
            parse_junit(junit(FORK_TESTS).replace('failures="0"', 'failures="NaN"'), FORK_TESTS)
        with self.assertRaisesRegex(ReleaseGateError, "counters are inconsistent"):
            parse_junit(junit(FORK_TESTS).replace('tests="5"', 'tests="4"', 1), FORK_TESTS)

    def test_invariant_profile_rejects_lower_or_vacant_configuration(self) -> None:
        source = "\n".join(
            (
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
        )
        profiles = {
            "default": {"solc": "0.8.26", "evm_version": "cancun", "optimizer": True, "optimizer_runs": 200, "via_ir": True},
            "task10_runtime": {"solc": "0.8.26", "evm_version": "cancun", "optimizer": True, "optimizer_runs": 200, "via_ir": False, "src": "src"},
            "task4_adversarial": {"fuzz": {"runs": 10_000, "fail_on_revert": True}},
            "task4_invariant": {"invariant": {"runs": 500, "depth": 128, "fail_on_revert": True, "show_metrics": True}},
        }
        validate_profiles(profiles, source)
        lowered = {key: dict(value) for key, value in profiles.items()}
        lowered["task4_invariant"] = {"invariant": dict(profiles["task4_invariant"]["invariant"], runs=499)}
        with self.assertRaises(ProfileError):
            validate_profiles(lowered, source)
        with self.assertRaises(ProfileError):
            validate_profiles(profiles, source.replace("assertGt(handler.successfulMint(), 0)", ""))

    def test_invariant_output_requires_exact_nonvacuous_call_table(self) -> None:
        validate_invariant_metrics(invariant_output())
        with self.assertRaisesRegex(ReleaseGateError, "vacant or reverted"):
            validate_invariant_metrics(invariant_output(vacant_selector="mint"))
        with self.assertRaisesRegex(ReleaseGateError, "invalid metrics"):
            validate_invariant_metrics(invariant_output(runs=499))
        with self.assertRaisesRegex(ReleaseGateError, "selector set mismatch"):
            validate_invariant_metrics(
                invariant_output().replace("| SystemInvariantHandler | slash | 10000 | 0 | 0 |", "")
            )

    def test_pipeline_fails_closed_at_each_required_failure_class(self) -> None:
        cases = (
            (
                "dependencies",
                lambda spec: spec.args[:2] == ("python3", "scripts/validate_dependencies.py"),
                lambda spec: CommandResult(1, "", "missing submodule"),
            ),
            (
                "solidity-format",
                lambda spec: spec.args[:3] == ("forge", "fmt", "--check"),
                lambda spec: CommandResult(1, "", "unformatted Solidity"),
            ),
            (
                "production-build-sizes",
                lambda spec: spec.args[:3] == ("forge", "build", "--force") and "--sizes" in spec.args,
                lambda spec: CommandResult(1, "", "runtime too large"),
            ),
            (
                "static-analysis",
                lambda spec: spec.args[:2] == ("forge", "lint"),
                lambda spec: CommandResult(1, "", "high severity lint"),
            ),
            (
                "unit",
                lambda spec: spec.env.get("RUN_TASK10_ANVIL_E2E") == "true",
                lambda spec: CommandResult(1, "", "deployment rehearsal failed"),
            ),
            (
                "fuzz-10000",
                lambda spec: "--fuzz-runs" in spec.args and "10000" in spec.args,
                lambda spec: CommandResult(1, "", "fuzz counterexample"),
            ),
            (
                "invariants-500x128",
                lambda spec: spec.validator == "invariant-metrics",
                lambda spec: CommandResult(0, invariant_output(vacant_selector="mint"), ""),
            ),
            (
                "routes-fork-5",
                lambda spec: spec.exact_tests == FORK_TESTS,
                lambda spec: CommandResult(0, junit(FORK_TESTS, skipped=True), ""),
            ),
            (
                "scanner",
                lambda spec: spec.args[:6] == (
                    "python3", "-m", "unittest", "discover", "-s", "scanner/tests"
                ),
                lambda spec: CommandResult(1, "", "scanner failure"),
            ),
            (
                "capacity",
                lambda spec: any(part.endswith("CapacitySimulation.t.sol") for part in spec.args),
                lambda spec: CommandResult(1, "", "capacity simulation failure"),
            ),
            (
                "website-unit",
                lambda spec: spec.cwd == "website" and spec.args == ("npm", "test"),
                lambda spec: CommandResult(1, "", "website failure"),
            ),
            (
                "website-build",
                lambda spec: spec.cwd == "website" and spec.args == ("npm", "run", "build"),
                lambda spec: CommandResult(1, "", "website build failure"),
            ),
            (
                "website-e2e",
                lambda spec: "scripts/validate_playwright_evidence.py" in spec.args,
                lambda spec: CommandResult(1, "", "browser evidence mismatch"),
            ),
            (
                "public-copy",
                lambda spec: spec.args == ("python3", "scripts/check_public_copy.py"),
                lambda spec: CommandResult(1, "", "forbidden public claim"),
            ),
        )
        self.assertEqual({expected_gate for expected_gate, _, _ in cases}, set(REQUIRED_GATE_IDS))
        for expected_gate, matches, failure in cases:
            with self.subTest(gate=expected_gate), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary) / "evidence"

                def runner(spec):
                    return failure(spec) if matches(spec) else self._passing_result(spec)

                with self.assertRaises(ReleaseGateError):
                    with redirect_stdout(io.StringIO()):
                        run_release(output, runner=runner, enforce_clean=False)
                summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["status"], "failed")
                self.assertEqual(summary["failedGate"], expected_gate)

    def test_toolchain_policy_is_exact(self) -> None:
        self.assertEqual(EXPECTED["forge"], "1.7.1")
        self.assertEqual(EXPECTED["cast"], "1.7.1")
        self.assertEqual(
            EXPECTED["forgeCommit"],
            EXPECTED["castCommit"],
        )
        validate_toolchain(dict(EXPECTED))
        with self.assertRaises(ToolchainError):
            validate_toolchain(dict(EXPECTED, node="latest"))


if __name__ == "__main__":
    unittest.main()
