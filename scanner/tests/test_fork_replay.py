from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scanner.metf.admission import GateStatus
from scanner.metf.fork_replay import (
    CONTRACT_KEY,
    EXPECTED_TESTS,
    ForkReplayError,
    parse_forge_results,
    run_forge_replay,
)


class ForkReplayParserTest(unittest.TestCase):
    def payload(self) -> dict:
        results = {}
        for _symbol, name in EXPECTED_TESTS:
            results[name] = {
                "status": "Success",
                "reason": None,
                "counterexample": None,
                "kind": {"Unit": {"gas": 123}},
                "decoded_logs": [
                    "native input wei: 10000000000000000",
                    "native output wei: 9800000000000000",
                ],
            }
        return {
            CONTRACT_KEY: {
                "duration": "1s",
                "test_results": results,
                "warnings": [],
            }
        }

    def test_exact_five_real_executions_produce_scanner_collector_passes(self) -> None:
        raw = json.dumps(
            self.payload(), sort_keys=True, separators=(",", ":")
        ).encode()
        gates = parse_forge_results(
            raw,
            maximum_roundtrip_loss_bps=300,
            evidence_sha256="aa" * 32,
        )
        self.assertEqual(tuple(gates), tuple(symbol for symbol, _ in EXPECTED_TESTS))
        self.assertTrue(all(gate.status is GateStatus.PASS for gate in gates.values()))
        self.assertTrue(all(gate.evidence_sha256 == ("aa" * 32,) for gate in gates.values()))

    def test_missing_failed_or_duplicate_json_never_passes(self) -> None:
        payload = self.payload()
        del payload[CONTRACT_KEY]["test_results"][EXPECTED_TESTS[0][1]]
        with self.assertRaises(ForkReplayError):
            parse_forge_results(
                json.dumps(payload).encode(),
                maximum_roundtrip_loss_bps=300,
                evidence_sha256="aa" * 32,
            )

        payload = self.payload()
        payload[CONTRACT_KEY]["test_results"][EXPECTED_TESTS[0][1]]["status"] = "Failure"
        with self.assertRaises(ForkReplayError):
            parse_forge_results(
                json.dumps(payload).encode(),
                maximum_roundtrip_loss_bps=300,
                evidence_sha256="aa" * 32,
            )

        duplicate = b'{"' + CONTRACT_KEY.encode() + b'":{},"' + CONTRACT_KEY.encode() + b'":{}}'
        with self.assertRaises(ForkReplayError):
            parse_forge_results(
                duplicate,
                maximum_roundtrip_loss_bps=300,
                evidence_sha256="aa" * 32,
            )

    def test_replay_forces_fresh_isolated_build_and_archives_build_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            contracts = root / "contracts"
            (contracts / "test" / "fork").mkdir(parents=True)
            (contracts / "out").mkdir()
            (contracts / "cache").mkdir()
            (contracts / "out" / "stale.json").write_text("stale")
            (contracts / "cache" / "stale.json").write_text("stale")
            (contracts / "foundry.toml").write_text("[profile.routes_fork]\n")
            (contracts / "test" / "fork" / "AdmissionRoutesFork.t.sol").write_text(
                "contract AdmissionRoutesForkTest {}\n"
            )
            (root / "dependencies.lock.json").write_text("{}\n")
            forge = root / "forge"
            forge.write_bytes(b"pinned-forge")
            forge.chmod(0o700)
            forge_sha = hashlib.sha256(forge.read_bytes()).hexdigest()
            solc = root / "solc-0.8.26"
            solc.write_bytes(b"pinned-solc")
            solc.chmod(0o700)
            solc_sha = hashlib.sha256(solc.read_bytes()).hexdigest()
            (root / "scanner").mkdir()
            (root / "scanner" / "forge.lock.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "forge": {
                            "version": "1.7.1",
                            "commit": "pinned",
                            "platforms": {
                                "darwin-arm64": {"sha256": forge_sha},
                                "linux-x86_64": {"sha256": forge_sha},
                            },
                        },
                        "solc": {
                            "version": "0.8.26",
                            "longVersion": "0.8.26+commit.8a97fa7a",
                            "platforms": {
                                "darwin-arm64": {"sha256": solc_sha},
                                "linux-x86_64": {"sha256": solc_sha},
                            },
                        },
                    }
                )
            )
            stdout = json.dumps(
                self.payload(), sort_keys=True, separators=(",", ":")
            ).encode()
            executed = []
            ephemeral_paths = []

            def fake_run(command, **kwargs):
                executed.append((list(command), kwargs))
                if Path(command[0]).name == "git":
                    return subprocess.CompletedProcess(command, 0, b"", b"")
                if command == [str(forge.resolve()), "--version"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        b"forge Version: 1.7.1\nCommit SHA: pinned\n",
                        b"",
                    )
                if command == [str(solc.resolve()), "--version"]:
                    return subprocess.CompletedProcess(
                        command,
                        0,
                        b"solc, the solidity compiler commandline interface\nVersion: 0.8.26+commit.8a97fa7a.Test\n",
                        b"",
                    )
                self.assertIn("--force", command)
                self.assertIn("--no-cache", command)
                self.assertEqual(command[command.index("--use") + 1], str(solc.resolve()))
                self.assertIn("--no-auto-detect", command)
                self.assertIn("--offline", command)
                out_path = Path(command[command.index("--out") + 1])
                cache_path = Path(command[command.index("--cache-path") + 1])
                build_info_path = Path(
                    command[command.index("--build-info-path") + 1]
                )
                ephemeral_paths.extend((out_path, cache_path, build_info_path))
                self.assertNotEqual(out_path, contracts / "out")
                self.assertNotEqual(cache_path, contracts / "cache")
                build_info_path.mkdir(parents=True)
                (build_info_path / "build.json").write_text(
                    json.dumps(
                        {
                            "id": "build-id",
                            "source_id_to_path": {"0": "test/fork/AdmissionRoutesFork.t.sol"},
                            "language": "Solidity",
                        },
                        sort_keys=True,
                    )
                )
                out_path.mkdir(parents=True)
                (out_path / "AdmissionRoutesForkTest.json").write_text(
                    json.dumps(
                        {
                            "metadata": json.dumps(
                                {
                                    "compiler": {
                                        "version": "0.8.26+commit.8a97fa7a"
                                    }
                                },
                                sort_keys=True,
                            )
                        },
                        sort_keys=True,
                    )
                )
                return subprocess.CompletedProcess(command, 0, stdout, b"")

            with patch.dict(
                os.environ,
                {
                    "FOUNDRY_SOLC": "/attacker/solc",
                    "FOUNDRY_CONFIG": "/attacker/foundry.toml",
                    "ETH_RPC_URL": "https://attacker.invalid",
                    "HOME": "/attacker/home",
                    "GIT_CONFIG_GLOBAL": "/attacker/gitconfig",
                    "GNUPGHOME": "/attacker/gnupg",
                    "NPM_CONFIG_USERCONFIG": "/attacker/npmrc",
                },
            ), patch("scanner.metf.fork_replay.subprocess.run", side_effect=fake_run):
                replay = run_forge_replay(
                    repo_root=root,
                    forge_binary=forge,
                    forge_sha256=forge_sha,
                    rpc_url="https://rpc.example",
                    snapshot_block=123,
                    snapshot_block_hash="0x" + "12" * 32,
                    evm_block_number=456,
                    maximum_roundtrip_loss_bps=300,
                    git_commit="ab" * 20,
                    solc_binary=solc,
                )

            archive = json.loads(replay.archive)
            self.assertEqual(
                archive["command"][-10:],
                [
                    "--force",
                    "--no-cache",
                    "--out",
                    "<ephemeral>/out",
                    "--cache-path",
                    "<ephemeral>/cache",
                    "--build-info",
                    "--build-info-path",
                    "<ephemeral>/build-info",
                    "-vv",
                ],
            )
            metadata = archive["buildMetadata"]
            self.assertTrue(metadata["force"])
            self.assertTrue(metadata["noCache"])
            self.assertEqual(metadata["forgeVersion"], "1.7.1")
            self.assertEqual(metadata["solcVersions"], ["0.8.26"])
            self.assertEqual(metadata["solcBinarySha256"], solc_sha)
            self.assertEqual(
                metadata["solcCanonicalLongVersion"],
                "0.8.26+commit.8a97fa7a",
            )
            self.assertEqual(len(metadata["buildInfo"]), 1)
            forge_environment = next(
                kwargs["env"]
                for command, kwargs in executed
                if command and command[0] == str(forge.resolve()) and "test" in command
            )
            self.assertNotIn("FOUNDRY_SOLC", forge_environment)
            self.assertNotIn("FOUNDRY_CONFIG", forge_environment)
            self.assertNotIn("ETH_RPC_URL", forge_environment)
            self.assertEqual(forge_environment["FOUNDRY_PROFILE"], "routes_fork")
            self.assertEqual(forge_environment["FORK_URL"], "https://rpc.example")
            self.assertNotEqual(forge_environment["HOME"], "/attacker/home")
            self.assertEqual(forge_environment["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertEqual(forge_environment["NPM_CONFIG_USERCONFIG"], os.devnull)
            self.assertNotEqual(forge_environment["GNUPGHOME"], "/attacker/gnupg")
            git_command, git_kwargs = next(
                (command, kwargs)
                for command, kwargs in executed
                if command and Path(command[0]).name == "git"
            )
            self.assertTrue(Path(git_command[0]).is_absolute())
            self.assertEqual(git_kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertEqual(git_kwargs["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
            self.assertNotEqual(git_kwargs["env"]["HOME"], "/attacker/home")
            self.assertEqual(
                metadata["testSourceSha256"],
                hashlib.sha256(
                    (contracts / "test" / "fork" / "AdmissionRoutesFork.t.sol").read_bytes()
                ).hexdigest(),
            )
            self.assertTrue(all(not path.exists() for path in ephemeral_paths))


if __name__ == "__main__":
    unittest.main()
