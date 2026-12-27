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

    def test_catalog_refresh_during_prompt_keeps_selection(self):
        with peer("refresh") as p:
            for n in range(2):
                self.assertEqual(
                    list(p.ask("hello", catalog.DEFAULT, "low", time.monotonic() + 2)),
                    ["Hi", str(n), {"inputTokens": 5}],
                )

    def test_selection_changes_during_prompt_are_rejected(self):
        for case in ("redirect-model", "redirect-effort", "redirect-missing"):
            with self.subTest(case=case), peer(case) as p:
                with self.assertRaisesRegex(RuntimeError, "selection changed"):
                    list(p.ask("hello", catalog.DEFAULT, "low", time.monotonic() + 2))

    def test_errors_are_bounded_and_redacted(self):
        for case, reason in [
            ("free", "free allowance"),
            ("foreign", "session"),
            ("oversize", "oversized"),
            ("native", "native"),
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

    def test_limit_hints_are_safe_and_rounded_up(self):
        from wing.acp import RateLimited, reject

        for error, seconds, label in [
            ({"data": {"errorName": "provider.free-limit", "retryAfterMs": 1234}}, 2, "free"),
            ({"message": "provider.free-limit"}, None, "free"),
            ({"code": 429, "message": "slow down"}, None, "rate limit"),
            ({"data": {"status": 429, "retryAfterMs": 42000}}, 42, "rate limit"),
            ({"error": {"type": "provider.rate-limit", "retryAfterMs": 90}}, 1, "rate limit"),
            ({"message": "Free usage limit reached"}, None, "free"),
        ]:
            with self.subTest(error=error):
                with self.assertRaises(RateLimited) as caught:
                    reject({**error, "response": {"body": "private diagnostic"}})
                exc = caught.exception
                self.assertEqual(exc.status_code, 429)
                self.assertEqual(exc.body.get("retry_after"), seconds)
                self.assertIn(label, str(exc))
                self.assertNotIn("private", str(exc) + str(exc.body))

    def test_free_limit_is_not_proof_of_account_exhaustion(self):
        from wing.acp import RateLimited, reject

        with self.assertRaises(RateLimited) as caught:
            reject({"data": {"errorName": "provider.free-limit", "status": 429}})
        text = str(caught.exception)
        self.assertIn("provider.free-limit", text)
        self.assertIn("this request", text)
        self.assertNotIn("exhausted", text)
        self.assertNotIn("reset", text)
        self.assertEqual(caught.exception.body, {})

    def test_message_only_http_429(self):
        from wing.acp import RateLimited, reject

        for message in (
            "Request failed with status code 429",
            "Upstream returned status: 429 Too Many Requests",
            "HTTP/1.1 429 Too Many Requests",
            "HTTP/2 429",
            "HTTP 429: slow down",
        ):
            with self.subTest(message=message):
                with self.assertRaises(RateLimited) as caught:
                    reject({"message": message + " (private diagnostic)"})
                self.assertNotIn("private", str(caught.exception))
                self.assertNotIn("provider.free-limit", str(caught.exception))
                self.assertEqual(caught.exception.body, {})

    def test_acp_quota_exceeded_is_terminal_rate_limit(self):
        from wing.acp import RateLimited, reject

        for error, seconds in [
            (
                {
                    "code": -32003,
                    "message": "Quota exceeded",
                    "data": {
                        "service": "session",
                        "errorName": "provider.quota",
                        "retryAfterMs": 61000,
                    },
                },
                61,
            ),
            ({"data": {"errorName": "provider.quota", "status": 402}}, None),
            ({"code": -32003, "message": "Quota exceeded"}, None),
            ({"data": {"type": "provider.quota"}, "message": "private"}, None),
        ]:
            with self.subTest(error=error), self.assertRaises(RateLimited) as caught:
                reject({**error, "response": {"body": "private diagnostic"}})
            exc = caught.exception
            self.assertEqual(exc.status_code, 429)
            self.assertEqual(exc.body.get("retry_after"), seconds)
            self.assertIn("provider.quota", str(exc))
            self.assertNotIn("free allowance", str(exc))
            self.assertNotIn("private", str(exc) + str(exc.body))

    def test_malformed_hints_or_unrelated_numbers_are_not_quota_signals(self):
        from wing.acp import RateLimited, reject

        for invalid in [-1, 0, True, "7", 1.5, 10**60]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(RateLimited) as caught:
                    reject({"data": {"type": "provider.free-limit", "retryAfterMs": invalid}})
                self.assertNotIn("retry_after", caught.exception.body)
        for error in [
            {"data": {"status": 500, "retryAfterMs": 4290}},
            {"code": -32602, "message": "argument 429 invalid"},
            {"message": "request id 429"},
            {"message": "Request failed with status code 4290"},
            {"message": "HTTP/2 4291"},
            {"message": "Request failed with status code 429", "data": {"status": 503}},
            {"message": "validation error", "data": {"retryAfterMs": 429}},
            {"message": "free usage limit", "data": {"status": 400}},
            {"code": -32429, "message": "request 429318"},
            {"error": {"response": {"body": "provider.free-limit"}, "status": 400}},
        ]:
            with self.subTest(error=error), self.assertRaisesRegex(RuntimeError, "ACP rejected"):
                reject(error)
