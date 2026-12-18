import sys
import time
import unittest
from pathlib import Path

from test_peer import peer

from wing.catalog import DEFAULT
from wing.wire import Failure, Wire


class Limits(unittest.TestCase):
    def test_pipe_backpressure_uses_same_deadline(self):
        wire = Wire([sys.executable, "-c", "import time;time.sleep(10)"])
        try:
            with self.assertRaises(TimeoutError):
                wire.send({"method": "large", "text": "x" * (2 << 20)}, time.monotonic() + 0.2)
        finally:
            wire.close()

    def test_rpc_rejects_ambiguous_frames(self):
        for data in ['{"jsonrpc":"2.0","id":1,"id":2}', '{"jsonrpc":"2.0","id":NaN}']:
            with self.subTest(data=data):
                wire = Wire([sys.executable, "-c", "import sys;print(sys.argv[1])", data])
                try:
                    with self.assertRaisesRegex(Failure, "invalid"):
                        wire.read(time.monotonic() + 2)
                finally:
                    wire.close()

    def test_recheck_model_and_mode_after_effort(self):
        for case in ("wrong-mode", "wrong-model", "wrong-effort", "disappeared"):
            with self.subTest(case=case), peer(case) as session:
                with self.assertRaisesRegex(Failure, "mismatch"):
                    list(session.ask("never delivered", DEFAULT, "low", time.monotonic() + 2))

    def test_broken_init_never_keeps_workspace(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d, patch.object(tempfile, "tempdir", d):
            with self.assertRaises(FileNotFoundError):
                Wire([str(Path(d) / "missing")])
            self.assertEqual(list(Path(d).iterdir()), [])
