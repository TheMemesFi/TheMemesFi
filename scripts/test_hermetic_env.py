#!/usr/bin/env python3
"""Adversarial tests for release subprocess isolation and executable binding."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import unittest

from hermetic_env import (
    HermeticEnvironmentError,
    bind_command,
    closed_environment,
    resolve_executable,
    validate_executable,
)


class HermeticEnvironmentTest(unittest.TestCase):
    def test_user_git_npm_gpg_and_xdg_state_is_replaced(self) -> None:
        hostile = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": "/attacker/home",
            "GNUPGHOME": "/attacker/gnupg",
            "GIT_CONFIG_GLOBAL": "/attacker/gitconfig",
            "GIT_CONFIG_SYSTEM": "/attacker/system-gitconfig",
            "NPM_CONFIG_USERCONFIG": "/attacker/npmrc",
            "NPM_CONFIG_GLOBALCONFIG": "/attacker/global-npmrc",
            "XDG_CONFIG_HOME": "/attacker/config",
            "SSH_AUTH_SOCK": "/attacker/agent",
            "GPG_AGENT_INFO": "/attacker/gpg-agent",
            "AWS_SECRET_ACCESS_KEY": "must-not-leak",
            "LC_CTYPE": "attacker-locale",
        }
        environment = closed_environment(
            {"FOUNDRY_PROFILE": "task4_invariant"}, hostile
        )

        home = Path(environment["HOME"])
        self.assertTrue(home.is_dir())
        self.assertNotEqual(str(home), hostile["HOME"])
        self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
        self.assertEqual(environment["PATH"], hostile["PATH"])
        self.assertEqual(environment["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(environment["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(environment["GIT_CONFIG_SYSTEM"], os.devnull)
        self.assertEqual(environment["GIT_CONFIG_COUNT"], "0")
        self.assertEqual(environment["GIT_TERMINAL_PROMPT"], "0")
        user_config = Path(environment["NPM_CONFIG_USERCONFIG"])
        global_config = Path(environment["NPM_CONFIG_GLOBALCONFIG"])
        self.assertNotEqual(user_config, global_config)
        for config in (user_config, global_config):
            self.assertTrue(config.is_relative_to(home))
            self.assertTrue(config.is_file())
            self.assertEqual(config.read_text(encoding="utf-8"), "")
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
        self.assertTrue(
            Path(environment["NPM_CONFIG_CACHE"]).is_relative_to(home)
        )
        self.assertTrue(Path(environment["GNUPGHOME"]).is_relative_to(home))
        self.assertEqual(
            stat.S_IMODE(Path(environment["GNUPGHOME"]).stat().st_mode), 0o700
        )
        self.assertTrue(Path(environment["XDG_CONFIG_HOME"]).is_relative_to(home))
        self.assertEqual(environment["LC_ALL"], "C")
        self.assertEqual(environment["FOUNDRY_PROFILE"], "task4_invariant")
        for forbidden in (
            "AWS_SECRET_ACCESS_KEY",
            "GPG_AGENT_INFO",
            "SSH_AUTH_SOCK",
            "LC_CTYPE",
        ):
            self.assertNotIn(forbidden, environment)

    def test_callers_cannot_reopen_reserved_configuration(self) -> None:
        for key in (
            "HOME",
            "GNUPGHOME",
            "GIT_CONFIG_GLOBAL",
            "NPM_CONFIG_USERCONFIG",
            "XDG_CONFIG_HOME",
        ):
            with self.subTest(key=key), self.assertRaises(
                HermeticEnvironmentError
            ):
                closed_environment({key: "/attacker"}, {"PATH": os.defpath})
        with self.assertRaises(HermeticEnvironmentError):
            closed_environment({"SAFE": "bad\x00value"}, {"PATH": os.defpath})

    def test_commands_bind_to_one_absolute_executable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            executable = root / "trusted-tool"
            executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable.chmod(0o700)
            environment = closed_environment(inherited={"PATH": str(root)})

            resolved = resolve_executable("trusted-tool", environment)
            self.assertEqual(resolved, executable.resolve())
            self.assertEqual(
                bind_command(("trusted-tool", "--version"), environment),
                (str(executable.resolve()), "--version"),
            )
            self.assertTrue(str(resolved).startswith(os.sep))

            non_executable = root / "data"
            non_executable.write_text("not executable", encoding="utf-8")
            with self.assertRaises(HermeticEnvironmentError):
                validate_executable(non_executable)
            with self.assertRaises(HermeticEnvironmentError):
                resolve_executable("missing", environment)


if __name__ == "__main__":
    unittest.main()
