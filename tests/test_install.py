import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Installation(unittest.TestCase):
    def test_install_has_only_runtime_and_never_replaces(self):
        with tempfile.TemporaryDirectory() as home:
            dest = Path(home) / "plugins" / "openwing"

            def install():
                return subprocess.run(
                    [sys.executable, "install.py"],
                    env={**os.environ, "HERMES_HOME": home},
                    capture_output=True,
                    text=True,
                )

            trial = install()
            self.assertEqual(trial.returncode, 0, trial.stderr)
            self.assertTrue((dest / "plugin.yaml").exists())
            self.assertEqual(
                (dest / "wing" / "client.py").read_bytes(), Path("wing/client.py").read_bytes()
            )
            self.assertFalse((dest / "tests").exists())
            self.assertFalse((dest / ".git").exists())
            sentinel = dest / "plugin.yaml"
            sentinel.write_text("local edits")
            self.assertNotEqual(install().returncode, 0)
            self.assertEqual(sentinel.read_text(), "local edits")
            self.assertFalse((Path(home) / "config.yaml").exists())
