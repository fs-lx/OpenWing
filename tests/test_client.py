import sys
import time
import unittest
from pathlib import Path

from test_dialogue import TOOLS, USER

from wing.catalog import DEFAULT


def client(case="slow", **kw):
    from wing.client import Client

    return Client(
        argv=[sys.executable, str(Path(__file__).with_name("peer.py").resolve()), case], **kw
    )


def request(c, **kw):
    args = dict(model=DEFAULT, messages=[USER], tools=TOOLS, timeout=3, wing_session="a")
    return c.chat.completions.create(**{**args, **kw})


class ClientTests(unittest.TestCase):
    def test_text_stream_and_sync(self):
        with client() as c:
            stream = request(c, stream=True)
            self.assertEqual(next(stream).choices[0].delta.content, "first")
            other = list(stream)
            self.assertEqual(other[0].choices[0].delta.content, "second")
            self.assertEqual(other[-1].choices[0].finish_reason, "stop")
            self.assertEqual(other[-1].usage.prompt_tokens, 5)
            self.assertEqual(request(c).choices[0].message.content, "firstsecond")

    def test_tool_after_terminal_without_private_thoughts(self):
        with client("tool") as c:
            chunks = list(request(c, stream=True))
            self.assertEqual(len(chunks), 1)
            delta = chunks[0].choices[0].delta
            self.assertFalse(delta.content)
            self.assertEqual(delta.tool_calls[0].function.name, "read_file")
            self.assertNotIn("private", str(chunks))
        with client("cancelled") as c:
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                request(c)

    def test_metering_counts_cache_and_reasoning_once(self):
        from wing.client import meter

        counts = meter(
            dict(
                inputTokens=11,
                outputTokens=3,
                thoughtTokens=5,
                cachedReadTokens=19,
                cachedWriteTokens=7,
                totalTokens=45,
            )
        )
        self.assertEqual(
            (counts["prompt_tokens"], counts["completion_tokens"], counts["total_tokens"]),
            (37, 8, 45),
        )
        self.assertEqual(counts["prompt_tokens_details"]["cached_tokens"], 19)
        self.assertEqual(counts["completion_tokens_details"]["reasoning_tokens"], 5)
        self.assertIsNone(meter({}))

    def test_reuse_requires_exact_scope_history_policy_and_result(self):
        with client("reuse") as c:
            msg = request(c).choices[0].message
            calls = [x.model_dump(exclude_none=True) for x in msg.tool_calls]
            trail = [
                USER,
                dict(role="assistant", content=None, tool_calls=calls),
                dict(role="tool", content="new", tool_call_id=calls[0]["id"]),
            ]
            self.assertEqual(request(c, messages=trail).choices[0].message.content, "next1")
            trail += [dict(role="assistant", content="next1"), dict(role="user", content="more")]
            self.assertEqual(request(c, messages=trail).choices[0].message.content, "next2")
            self.assertEqual([x["reused"] for x in c.stats], [False, True, True])
            # Compare the same input with a full retransmit, not a different, shorter question.
            from wing.dialogue import Request

            full = Request(trail[:3], TOOLS).prompt()
            self.assertLess(c.stats[1]["bytes"], len(full.encode()))
        for delta in (
            {"wing_session": "b"},
            {"tools": TOOLS + [{"type": "function", "function": {"name": "x"}}]},
            {"reasoning_effort": "high"},
            {"parallel_tool_calls": False},
            {"wing_session": None},
            {"modified": True},
        ):
            with self.subTest(delta=delta), client("reuse") as c:
                msg = request(c).choices[0].message
                items = [
                    {"role": "user", "content": "edited"} if delta.pop("modified", False) else USER,
                    dict(
                        role="assistant",
                        content="",
                        tool_calls=[msg.tool_calls[0].model_dump(exclude_none=True)],
                    ),
                    dict(
                        role="tool",
                        content="new",
                        tool_call_id=msg.tool_calls[0].id,
                    ),
                ]
                self.assertEqual(
                    request(c, messages=items, **delta).choices[0].message.content, "fresh"
                )
                self.assertFalse(c.stats[-1]["reused"])

    def test_consumer_must_exhaust_stream_to_reuse(self):
        with client("reuse") as c:
            stream = request(c, stream=True)
            action = (
                next(stream)
                .choices[0]
                .delta.tool_calls[0]
                .model_dump(exclude={"index"}, exclude_none=True)
            )
            stream.close()
            request(
                c,
                messages=[
                    USER,
                    dict(role="assistant", content="", tool_calls=[action]),
                    dict(role="tool", content="new", tool_call_id=action["id"]),
                ],
            )
            self.assertFalse(c.stats[-1]["reused"])

    def test_cancel_during_read_and_idle_expiry(self):
        from concurrent.futures import ThreadPoolExecutor

        with client("stall") as c, ThreadPoolExecutor(max_workers=1) as pool:
            stream = request(c, stream=True)
            next(stream)
            f = pool.submit(next, stream)
            time.sleep(0.05)
            stream.close()
            with self.assertRaises((RuntimeError, StopIteration)):
                f.result(timeout=1)
        with client("tool", idle=0.06) as c:
            request(c)
            self.assertTrue(c.warm)
            time.sleep(0.16)
            self.assertFalse(c.warm)

    def test_no_replay_on_wrong_channel_or_untrusted_receipts(self):
        for case in ["native", "running", "free", "mix", "forged", "compacted", "nested"]:
            with self.subTest(case=case), client(case) as c:
                with self.assertRaises(RuntimeError):
                    request(c)
                self.assertEqual(len(c.stats), 1)
                self.assertFalse(c.warm)

    def test_blocked_batches_signal_no_automatic_replay(self):
        from wing.actions import RejectedAction

        for case in ("tool-cancelled", "native", "access", "mix", "forged", "nested", "redirect"):
            with self.subTest(case=case), client(case) as c:
                with self.assertRaises(RejectedAction):
                    list(request(c, stream=True))
                self.assertFalse(c.warm)
                self.assertEqual([s["proposals"] for s in c.stats], [0])

    def test_prose_echo_is_not_a_tool_request(self):
        with client("echo") as c:
            r = request(c).choices[0]
            self.assertEqual(r.finish_reason, "stop")
            self.assertIsNone(r.message.tool_calls)
            self.assertIn("<wing>", r.message.content)

    def test_parallel_verified_batch_released_atomically(self):
        from wing.actions import RejectedAction

        with client("multi") as c:
            msg = request(c).choices[0].message
            self.assertEqual(len(msg.tool_calls), 2)
            self.assertNotEqual(msg.tool_calls[0].id, msg.tool_calls[1].id)
            self.assertFalse(msg.content)
            with self.assertRaisesRegex(RejectedAction, "too many proposals"):
                request(c, parallel_tool_calls=False)
            self.assertEqual(c.stats[-1]["proposals"], 0)
            self.assertFalse(c.warm)

    def test_deadline_after_first_chunk_cannot_commit(self):
        with client("slow") as c:
            stream = request(c, stream=True, timeout=0.4)
            next(stream)
            time.sleep(0.43)
            with self.assertRaises(TimeoutError):
                next(stream)
            self.assertFalse(c.warm)

    def test_abandon_stream_releases_child(self):
        import gc

        with client("stall") as c:
            stream = request(c, stream=True)
            next(stream)
            child = stream.peer.wire.proc
            del stream
            self.assertIsNotNone(child.poll())
            gc.collect()
            self.assertFalse(c.warm)

    def test_cancel_during_initialize(self):
        from concurrent.futures import ThreadPoolExecutor

        with client("hang") as c, ThreadPoolExecutor(max_workers=1) as pool:
            stream = request(c, stream=True)
            pending = pool.submit(next, stream)
            time.sleep(0.1)
            stream.close()
            with self.assertRaises((RuntimeError, StopIteration)):
                pending.result(timeout=0.8)

    def test_recycle_after_eight(self):
        history = [USER]
        with client("chat") as c:
            for i in range(9):
                resp = request(c, messages=history, reasoning_effort="low")
                self.assertEqual(resp.choices[0].message.content, "Hi" + str(i % 8))
                history += [dict(role="assistant", content=resp.choices[0].message.content), USER]
            self.assertEqual(sum(x["reused"] for x in c.stats), 7)

    def test_isolated_concurrent_requests(self):
        from concurrent.futures import ThreadPoolExecutor

        with client("slow") as c, ThreadPoolExecutor(max_workers=2) as pool:
            received = list(
                pool.map(
                    lambda key: request(c, wing_session=key).choices[0].message.content, ["a", "b"]
                )
            )
            self.assertEqual(received, ["firstsecond"] * 2)
            self.assertFalse(any(s["reused"] for s in c.stats))

    def test_paid_model_fails_before_start(self):
        with client("stall") as c:
            with self.assertRaisesRegex(RuntimeError, "unapproved"):
                request(c, model="opencode/deepseek-v4.1-flash")
            self.assertEqual(len(c.stats), 0)

    def test_stream_tail_is_delivered(self):
        with client("tiny") as c:
            self.assertEqual(
                "".join(x.choices[0].delta.content or "" for x in request(c, stream=True)), "<"
            )

    def test_abort_cancelled_tool_before_release(self):
        with client("tool-cancelled") as c:
            s = request(c, stream=True)
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                next(s)
            self.assertFalse(c.warm)

    def test_absent_scope_never_parks(self):
        with client("tool") as c:
            request(c, wing_session=None)
            self.assertFalse(c.warm)

    def test_repeat_after_a_result_cannot_execute_twice(self):
        with client("same") as c:
            msg = request(c).choices[0].message
            trail = [
                USER,
                msg.model_dump(exclude_none=True),
                dict(role="tool", content="already finished", tool_call_id=msg.tool_calls[0].id),
            ]
            with self.assertRaisesRegex(RuntimeError, "repeat"):
                request(c, messages=trail)
            self.assertFalse(c.warm)
            self.assertEqual(len(c.stats), 2)
            trail.append(dict(role="user", content="check again"))
            self.assertEqual(request(c, messages=trail).choices[0].finish_reason, "tool_calls")

    def test_none_has_no_mcp_and_required_fails_closed(self):
        from wing.actions import RejectedAction

        with client("disabled") as c:
            self.assertEqual(request(c, tool_choice="none").choices[0].finish_reason, "stop")
        with client("echo") as c:
            with self.assertRaises(RejectedAction):
                list(request(c, tool_choice="required", stream=True))

    def test_native_read_is_never_a_hermes_proposal(self):
        from wing.actions import RejectedAction

        for choice in ("auto", "none"):
            with self.subTest(choice=choice), client("native-read") as c:
                with self.assertRaisesRegex(RejectedAction, "native read blocked"):
                    list(request(c, tools=TOOLS, tool_choice=choice, stream=True))
                self.assertFalse(c.warm)
                self.assertEqual([r["proposals"] for r in c.stats], [0])

    def test_close_cancels_inflight_read_without_orphan_helper(self):
        from concurrent.futures import ThreadPoolExecutor

        with client("stall") as c, ThreadPoolExecutor(max_workers=1) as pool:
            stream = request(c, stream=True)
            next(stream)
            path = stream.peer.wire.cwd.parent
            f = pool.submit(next, stream)
            c.close()
            with self.assertRaises((RuntimeError, StopIteration)):
                f.result(timeout=1)
            self.assertFalse(path.exists())
            self.assertFalse(c.warm)
