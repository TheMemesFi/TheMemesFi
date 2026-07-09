#!/usr/bin/env python3
"""Contract test for the single release-verification dispatcher."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


REPOSITORY = Path(__file__).resolve().parent.parent
SCRIPT = REPOSITORY / "scripts/verify-release.sh"


class VerifyReleaseDispatcherTest(unittest.TestCase):
    def test_runs_the_current_release_gates_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            log_path = temp_path / "commands.log"
            python_stub = temp_path / "python3"
            forge_stub = temp_path / "forge"
            python_stub.write_text(
                "#!/usr/bin/env bash\nprintf 'python3' >> \"$COMMAND_LOG\"\n"
                "printf ' %s' \"$@\" >> \"$COMMAND_LOG\"\nprintf '\\n' >> \"$COMMAND_LOG\"\n",
                encoding="utf-8",
            )
            forge_stub.write_text(
                "#!/usr/bin/env bash\nprintf 'forge' >> \"$COMMAND_LOG\"\n"
                "printf ' %s' \"$@\" >> \"$COMMAND_LOG\"\nprintf '\\n' >> \"$COMMAND_LOG\"\n",
                encoding="utf-8",
            )
            python_stub.chmod(0o755)
            forge_stub.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = "{}:{}".format(temp_path, env["PATH"])
            env["COMMAND_LOG"] = str(log_path)

            result = subprocess.run(
                ["bash", str(SCRIPT)],
                cwd=str(REPOSITORY),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                log_path.read_text(encoding="utf-8").splitlines(),
                [
                    "python3 scripts/validate_dependencies.py --lock dependencies.lock.json --root contracts/lib",
                    "forge fmt --check",
                    "forge build",
                    "forge test",
                ],
            )


if __name__ == "__main__":
    unittest.main()
