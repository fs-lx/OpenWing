import os
import sys
import time
import unittest
from pathlib import Path

from wing import catalog


def peer(case="chat", timeout=2):
    from wing.acp import Peer

    return Peer(
        [sys.executable, str(Path(__file__).with_name("peer.py").resolve()), case],
        time.monotonic() + timeout,
    )


class Exchange(unittest.TestCase):
    def test_two_turns_on_one_wire(self):
        with peer() as p:
            self.assertEqual(p.models, [catalog.DEFAULT])
            for n in range(2):
                self.assertEqual(
                    list(p.ask("hello", catalog.DEFAULT, "medium", time.monotonic() + 2)),
                    ["Hi", str(n), {"inputTokens": 5}],
                )

    def test_environment_and_policy(self):
        from unittest.mock import patch

        with patch.dict(
            os.environ, {"TEST_API_KEY": "synthetic", "CODEXHOST_RUNTIME_TOKEN": "synthetic"}
        ):
            with peer("policy") as p:
                workspace = p.cwd
                self.assertTrue(workspace.is_dir())
            self.assertFalse(workspace.exists())

    def test_unavailable_model(self):
        with peer() as p:
            with self.assertRaisesRegex(RuntimeError, "model"):
                list(p.ask("hello", "opencode/new-free", "low", time.monotonic() + 2))

    def test_errors_are_bounded_and_redacted(self):
        for case, reason in [
            ("free", "free allowance"),
            ("foreign", "session"),
            ("oversize", "oversized"),
            ("native", "pending"),
            ("running", "native"),
            ("bad-json", "invalid"),
            ("early", "ended"),
            ("access", "denied"),
            ("fs", "denied"),
            ("cancelled", "incomplete"),
            ("redirect", "selection"),
            ("bad-usage", "usage"),
        ]:
            with self.subTest(case=case), peer(case) as p:
                with self.assertRaisesRegex(RuntimeError, reason) as problem:
                    list(p.ask("hello", catalog.DEFAULT, "low", time.monotonic() + 2))
                self.assertNotIn("do not leak", str(problem.exception))

    def test_timeout_waiting_for_output(self):
        with peer("timeout") as p:
            with self.assertRaises(TimeoutError):
                list(p.ask("hello", catalog.DEFAULT, "low", time.monotonic() + 0.15))
