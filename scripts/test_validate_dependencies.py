#!/usr/bin/env python3
"""Behavioral tests for the Foundry dependency lock validator."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import validate_dependencies


SCRIPT = Path(__file__).with_name("validate_dependencies.py")


def run(*args: str, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd),
        check=check,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


class DependencyValidatorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.dependency_source = self.base / "dependency-source"
        self.repository = self.base / "release"

        self._init_repository(self.dependency_source)
        (self.dependency_source / "Dependency.sol").write_text(
            "// SPDX-License-Identifier: MIT\n", encoding="utf-8"
        )
        run("git", "add", "Dependency.sol", cwd=self.dependency_source)
        run("git", "commit", "-m", "dependency", cwd=self.dependency_source)
        self.commit = run(
            "git", "rev-parse", "HEAD", cwd=self.dependency_source
        ).stdout.strip()

        self._init_repository(self.repository)
        (self.repository / "LICENSE").write_text(
            "MIT License\n\nCopyright (c) 2026 mETF contributors\n",
            encoding="utf-8",
        )
        run(
            "git",
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(self.dependency_source),
            "contracts/lib/example",
            cwd=self.repository,
        )
        run("git", "add", ".", cwd=self.repository)
        run("git", "commit", "-m", "release", cwd=self.repository)

        self.lock = self.repository / "dependencies.lock.json"
        self.manifest = {
            "version": 1,
            "dependencies": [
                {
                    "name": "example",
                    "repository": str(self.dependency_source),
                    "commit": self.commit,
                    "localPath": "contracts/lib/example",
                }
            ],
        }
        self._write_lock()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _init_repository(self, path: Path) -> None:
        path.mkdir(parents=True)
        run("git", "init", "-q", cwd=path)
        run("git", "config", "user.email", "tests@example.invalid", cwd=path)
        run("git", "config", "user.name", "Dependency Validator Tests", cwd=path)

    def _write_lock(self) -> None:
        self.lock.write_text(
            json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8"
        )

    def _validate(self) -> subprocess.CompletedProcess:
        return run(
            sys.executable,
            str(SCRIPT),
            "--lock",
            str(self.lock),
            "--root",
            "contracts/lib",
            cwd=self.repository,
            check=False,
        )

    def test_accepts_exact_clean_submodule_and_mit_license(self) -> None:
        result = self._validate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("validated 1 pinned dependencies", result.stdout)

    def test_rejects_floating_revision(self) -> None:
        self.manifest["dependencies"][0]["commit"] = "main"
        self._write_lock()

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("40-character", result.stderr)

    def test_rejects_exact_but_mismatched_commit(self) -> None:
        wrong_commit = "0" * 40
        self.manifest["dependencies"][0]["commit"] = wrong_commit
        self._write_lock()

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected {}".format(wrong_commit), result.stderr)

    def test_rejects_dirty_dependency(self) -> None:
        (self.repository / "contracts/lib/example/untracked.txt").write_text(
            "dirty\n", encoding="utf-8"
        )

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dirty", result.stderr)

    def test_rejects_missing_submodule(self) -> None:
        shutil.rmtree(self.repository / "contracts/lib/example")

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing", result.stderr)

    def test_rejects_absent_mit_license(self) -> None:
        (self.repository / "LICENSE").unlink()

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MIT license", result.stderr)

    def test_rejects_unlocked_submodule_under_dependency_root(self) -> None:
        second_source = self.base / "second-source"
        self._init_repository(second_source)
        (second_source / "Dependency.sol").write_text(
            "// SPDX-License-Identifier: MIT\n", encoding="utf-8"
        )
        run("git", "add", "Dependency.sol", cwd=second_source)
        run("git", "commit", "-m", "dependency", cwd=second_source)
        run(
            "git",
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(second_source),
            "contracts/lib/unlocked",
            cwd=self.repository,
        )

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not locked", result.stderr)

    def test_rejects_unlocked_index_gitlink_without_gitmodules_entry(self) -> None:
        hidden_path = "contracts/lib/hidden-gitlink"
        run(
            "git",
            "update-index",
            "--add",
            "--cacheinfo",
            "160000,{},{}".format(self.commit, hidden_path),
            cwd=self.repository,
        )

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gitlinks under dependency root are not locked", result.stderr)
        self.assertIn(hidden_path, result.stderr)

    def test_rejects_unlocked_embedded_git_checkout(self) -> None:
        hidden_checkout = self.repository / "contracts/lib/hidden/checkout"
        self._init_repository(hidden_checkout)

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checkouts under dependency root are not locked", result.stderr)
        self.assertIn("contracts/lib/hidden/checkout", result.stderr)

    def test_rejects_symlinked_directory_with_nested_git_checkout(self) -> None:
        external_root = self.base / "external-root"
        self._init_repository(external_root / "nested/checkout")
        symlink_path = self.repository / "contracts/lib/linked"
        symlink_path.symlink_to(external_root, target_is_directory=True)

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlinked directory", result.stderr)
        self.assertIn("contracts/lib/linked", result.stderr)

    def test_rejects_nested_tracked_symlink_inside_locked_dependency(self) -> None:
        nested = self.dependency_source / "nested"
        nested.mkdir()
        symlink_path = nested / "DependencyLink.sol"
        symlink_path.symlink_to("../Dependency.sol")
        run("git", "add", "nested/DependencyLink.sol", cwd=self.dependency_source)
        run("git", "commit", "-m", "add tracked nested symlink", cwd=self.dependency_source)
        updated_commit = run(
            "git", "rev-parse", "HEAD", cwd=self.dependency_source
        ).stdout.strip()

        checkout = self.repository / "contracts/lib/example"
        run("git", "fetch", "origin", cwd=checkout)
        run("git", "checkout", updated_commit, cwd=checkout)
        run("git", "add", "contracts/lib/example", cwd=self.repository)
        self.manifest["dependencies"][0]["commit"] = updated_commit
        self._write_lock()

        result = self._validate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlinked file entry", result.stderr)
        self.assertIn(
            "contracts/lib/example/nested/DependencyLink.sol", result.stderr
        )

    def test_rejects_dangling_symlink_classified_as_file_name(self) -> None:
        dependency_root = self.repository / "contracts/lib"
        symlink_path = dependency_root / "dangling"
        symlink_path.symlink_to(
            self.base / "missing-target", target_is_directory=True
        )
        self.assertTrue(symlink_path.is_symlink())
        self.assertFalse(symlink_path.exists())

        walk_result = [(str(dependency_root), [], [symlink_path.name])]
        with mock.patch.object(
            validate_dependencies.os, "walk", return_value=walk_result
        ):
            with self.assertRaisesRegex(
                validate_dependencies.ValidationError,
                r"symlinked .*contracts/lib/dangling",
            ):
                validate_dependencies.find_embedded_checkouts(
                    self.repository, dependency_root
                )

    def test_normalizes_entry_inspection_error_as_validation_error(self) -> None:
        dependency_root = self.repository / "contracts/lib"
        denied_path = dependency_root / "denied"
        permission_error = PermissionError(13, "permission denied", str(denied_path))
        walk_result = [(str(dependency_root), [], [denied_path.name])]

        with mock.patch.object(
            validate_dependencies.os, "walk", return_value=walk_result
        ):
            with mock.patch.object(Path, "lstat", side_effect=permission_error):
                with self.assertRaisesRegex(
                    validate_dependencies.ValidationError,
                    r"cannot inspect dependency entry.*permission denied",
                ):
                    validate_dependencies.find_embedded_checkouts(
                        self.repository, dependency_root
                    )

    def test_normalizes_walk_permission_error_as_validation_error(self) -> None:
        denied_path = self.repository / "contracts/lib/denied"
        permission_error = PermissionError(13, "permission denied", str(denied_path))

        def walk_with_permission_error(*args, **kwargs):
            onerror = kwargs.get("onerror")
            self.assertIsNotNone(onerror, "os.walk must receive an onerror callback")
            onerror(permission_error)
            return []

        with mock.patch.object(
            validate_dependencies.os,
            "walk",
            side_effect=walk_with_permission_error,
        ):
            with self.assertRaisesRegex(
                validate_dependencies.ValidationError,
                r"cannot traverse dependency root.*permission denied",
            ):
                validate_dependencies.find_embedded_checkouts(
                    self.repository, self.repository / "contracts/lib"
                )


if __name__ == "__main__":
    unittest.main()
