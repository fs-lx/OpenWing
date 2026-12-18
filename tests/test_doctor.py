import json
import subprocess
import sys
import unittest
from pathlib import Path


class Doctor(unittest.TestCase):
    def test_diagnostic_never_sends_chat_and_redacts_paths(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cmd = Path(tmp) / "opencode"
            cmd.write_text(
                f'#!{sys.executable}\nimport sys,runpy\nsys.argv=["fixture","catalog"]\nrunpy.run_path({str(Path(__file__).with_name("peer.py").resolve())!r})\n'
            )
            cmd.chmod(0o700)
            proc = subprocess.run(
                [sys.executable, "-m", "wing", "--check-all"],
                env={**os.environ, "OPENWING_COMMAND": str(cmd)},
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["models"], {"opencode/deepseek-v4.1-flash-free": ["low", "high"]})
            self.assertNotIn(tmp, proc.stdout)
