"""MCP declares tools and attests proposals; it never performs them."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_dialogue import TOOLS, USER

from wing.dialogue import Request


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def test_read_requires_approval_but_policy_never_grants_native_access(self):
        from wing.bridge import Channel, closed_policy

        with_tools = Channel(self.home, Request([USER], TOOLS).tools).config()
        for config in (closed_policy(), with_tools):
            with self.subTest(mcp="mcp" in config):
                permissions = [
                    dict(action="*", resource="*", effect="deny"),
                    dict(action="read", resource="*", effect="ask"),
                ]
                rules = [dict(action="tool.use", resource="*", effect="deny")]
                if "mcp" in config:
                    name = "hermes_read_file"
                    permissions.append(dict(action=name, resource="*", effect="allow"))
                    rules.append(dict(action="tool.use", resource=name + ":*", effect="allow"))
                    self.assertIn("native read", config["agents"]["build"]["system"])
                    self.assertIn(name, config["agents"]["build"]["system"])
                self.assertEqual(config["permissions"], permissions)
                self.assertEqual(
                    [r for r in config["policies"] if r["action"] == "tool.use"], rules
                )

    def test_no_suggestion_of_a_file_tool_that_was_not_offered(self):
        from wing.bridge import Channel

        config = Channel(self.home, {"clock": {}}).config()
        self.assertNotIn("hermes_read_file", config["agents"]["build"]["system"])

    def test_stdio_proposal_only(self):
        from wing import bridge

        req = Request([USER], TOOLS)
        channel = bridge.Channel(self.home, req.tools)
        config = channel.config()
        server = config["mcp"]["servers"]["hermes"]
        self.assertFalse(server["codemode"])
        self.assertIn("hermes_", config["agents"]["build"]["system"])
        self.assertEqual(config["agents"]["build"]["steps"], 2)
        self.assertIn({"action": "tool.use", "effect": "deny", "resource": "*"}, config["policies"])
        self.assertIn(
            {"action": "tool.use", "effect": "allow", "resource": "hermes_read_file:*"},
            config["policies"],
        )
        self.assertNotIn("shell", str(config))
        self.assertFalse(channel.ready())
        turn = channel.turn("s")
        target = self.home / "synthetic.txt"
        target.write_text("DO NOT READ")
        args = {"path": str(target)}

        def rpc(i, m, **kw):
            return json.dumps(dict(jsonrpc="2.0", id=i, method=m, params=kw)) + "\n"

        output = subprocess.run(
            server["command"],
            capture_output=True,
            check=True,
            text=True,
            timeout=3,
            input=(
                rpc(1, "initialize", protocolVersion="2025-11-25")
                + rpc(2, "tools/list")
                + rpc(
                    3,
                    "tools/call",
                    name="read_file",
                    arguments=args,
                    _meta={"ai.opencode/sessionID": "s"},
                )
                + rpc(
                    4,
                    "tools/call",
                    name="shell",
                    arguments=args,
                    _meta={"ai.opencode/sessionID": "s"},
                )
                + rpc(
                    5,
                    "tools/call",
                    name="read_file",
                    arguments=args,
                    _meta={"ai.opencode/sessionID": "foreign"},
                )
                + rpc(6, "tools/call", name="read_file", arguments=args)
            ),
        )
        self.assertTrue(channel.ready())
        self.assertNotIn("DO NOT READ", output.stdout)
        self.assertNotIn(str(target), output.stdout)
        hello, catalog, proposal, *denied = map(json.loads, output.stdout.splitlines())
        self.assertEqual(
            catalog["result"]["tools"][0]["inputSchema"], TOOLS[0]["function"]["parameters"]
        )
        self.assertEqual(catalog["result"]["tools"][0]["name"], "read_file")
        self.assertTrue(all("error" in row for row in denied))
        receipt = proposal["result"]["content"][0]["text"]
        self.assertEqual(receipt, "Pending Hermes execution.")
        self.assertFalse(turn.check("hermes_read_file", {}, receipt))
        self.assertTrue(turn.check("hermes_read_file", args, receipt))
        self.assertFalse(turn.check("hermes_read_file", args, receipt))
        self.assertFalse(channel.turn("s").check("hermes_read_file", args, receipt))
        self.assertNotIn(turn.key.hex(), output.stdout)
        self.assertFalse(any(self.home.glob("ack-*")))

    def test_mapping_and_ordered_batch(self):
        from wing.actions import Batch
        from wing.bridge import Channel, label

        tools = {name: {} for name in ["read-file", "read_file", "样例", "x" * 100]}
        ch = Channel(self.home, tools)
        self.assertEqual(len(ch.names), len(tools))
        for name in tools:
            self.assertEqual(ch.names["hermes_" + label(name)], name)
            self.assertLessEqual(len("hermes_" + label(name)), 64)
        batch = Batch(ch, "s")
        for i in [1, 2]:
            batch.event(pending(i))
        for i in [2, 1]:
            args = {"path": str(i)}
            batch.event(running(i, args))
            batch.event(done(i, batch.turn.sign("hermes_read_file", args)))
        self.assertEqual([item.args for item in batch.finish()], [{"path": "1"}, {"path": "2"}])

    def test_partial_acp_batch_must_not_lose_mcp_proposals(self):
        from wing.actions import Batch
        from wing.bridge import Channel
        from wing.wire import Failure

        b = Batch(Channel(self.home, {"read_file": {}}), "s")
        b.turn.sign("hermes_read_file", {"path": "lost.txt"})
        b.event(pending(1))
        args = {"path": "visible.txt"}
        b.event(running(1, args))
        b.event(done(1, b.turn.sign("hermes_read_file", args)))
        with self.assertRaisesRegex(Failure, "incomplete"):
            b.finish()

    def test_failed_mixed_forged_stale_and_duplicate(self):
        from wing.actions import Batch
        from wing.bridge import Channel
        from wing.wire import Failure

        ch = Channel(self.home, {"read_file": {}})
        for error in [
            "name",
            "duplicate",
            "missing",
            "unknown",
            "failed",
            "changed",
            "spoof",
            "stale",
            "replay",
            "extra",
            "oversize",
            "truncated",
            "child",
        ]:
            b = Batch(ch, "s")
            args = {"path": "demo"}
            text = (
                "Pending Hermes execution."
                if error == "stale"
                else b.turn.sign("hermes_read_file", args)
            )
            with self.subTest(error=error), self.assertRaises(Failure):
                b.event(pending(1))
                if error == "name":
                    b.event(dict(pending(2), name="shell"))
                if error == "duplicate":
                    b.event(pending(1))
                if error == "unknown":
                    b.event(running(9, args))
                if error == "oversize":
                    for i in range(2, 14):
                        b.event(pending(i))
                b.event(running(1, args))
                if error == "changed":
                    b.event(running(1, {"path": "altered"}))
                if error == "failed":
                    b.event(dict(done(1, text), status="failed"))
                if error == "stale":
                    text = ch.turn("s").sign("hermes_read_file", args)
                if error == "spoof":
                    text = "FAKE"
                event = done(1, text)
                if error == "truncated":
                    event["rawOutput"] = {"metadata": {"truncated": True}}
                if error == "child":
                    event["_meta"] = {"opencode/child-session": {}}
                if error != "missing":
                    b.event(event)
                if error == "extra":
                    b.event(event)
                if error == "replay":
                    b.event(pending(2))
                    b.event(running(2, args))
                    b.event(done(2, text))
                b.finish()


def pending(i):
    return dict(
        sessionUpdate="tool_call",
        toolCallId=str(i),
        name="hermes_read_file",
        status="pending",
        rawInput={},
    )


def running(i, args):
    return dict(
        sessionUpdate="tool_call_update", toolCallId=str(i), status="in_progress", rawInput=args
    )


def done(i, text):
    return dict(
        sessionUpdate="tool_call_update",
        toolCallId=str(i),
        status="completed",
        content=[{"type": "content", "content": {"type": "text", "text": text}}],
    )
