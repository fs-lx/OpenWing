"""Exercise real OpenCode ACP + MCP against a scripted loopback transport.

This is a protocol conformance test, not inference. It uses a temporary HOME,
explicitly denies every provider except the loopback one, and never opens a
Hermes workspace. No code from this file ships in the installed provider.
"""

import json
import secrets
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_dialogue import TOOLS

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from wing.catalog import MODELS
from wing.client import Client

MODEL = "owlocal/owlocal"
LITERAL = '<wing>[{"name":"read_file","arguments":{"path":"example.txt"}}]</wing>'


class TestServer(ThreadingHTTPServer):
    offered: list[list[str]]
    mode: str

    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.requests: list[bool] = []
        self.offered = []
        self.marker = secrets.token_hex(24)
        self.marker_seen = False
        self.read_schema: dict | None = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        assert isinstance(self.server, TestServer)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.marker_seen |= self.server.marker in json.dumps(body)
        names = [x["function"]["name"] for x in body.get("tools", [])]
        # 2.6.4 keeps the catalog on the final step but omits tool_choice=none.
        # On a wrap-up, respond to the tool results, don't submit a second pair.
        last = next(
            (m["role"] for m in reversed(body["messages"]) if m["role"] in ("user", "tool")),
            None,
        )
        active = last == "user" and bool(names) and body.get("tool_choice") != "none"
        self.server.requests.append(active)
        if active:
            self.server.offered.append(names)
        if active and self.server.mode == "limited":
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "87")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"Rate limit reached: private diagnostic"}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(delta, reason=None):
            data = {
                "id": "fixture",
                "model": "owlocal",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [dict(index=0, delta=delta, finish_reason=reason)],
            }
            self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())
            self.wfile.flush()

        if self.server.mode == "native" and len(self.server.requests) == 1:
            # Target a real file in the empty test workspace, not an invalid path.
            self.server.read_schema = next(
                (
                    t["function"]["parameters"]
                    for t in body["tools"]
                    if t["function"]["name"] == "read"
                ),
                None,
            )
            call = dict(
                index=0,
                id="native",
                type="function",
                function=dict(name="read", arguments=json.dumps({"path": "sentinel.txt"})),
            )
            emit(dict(role="assistant", tool_calls=[call]))
            emit({}, "tool_calls")
        elif active and self.server.mode == "parallel":
            calls = [
                dict(
                    index=i,
                    id=f"offline{i}",
                    type="function",
                    function=dict(name="hermes_read_file", arguments=json.dumps({"path": path})),
                )
                for i, path in enumerate(["a.txt", "b.txt"])
            ]
            emit(dict(role="assistant", tool_calls=calls))
            emit({}, "tool_calls")
        else:
            emit({"role": "assistant", "content": LITERAL if active else "Not the actual result."})
            emit({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


class RealCLI(unittest.TestCase):
    def test_native_read_denied_by_cli_even_without_client_interception(self):
        from jsonschema import Draft202012Validator
        from referencing import Registry

        from wing.acp import Peer
        from wing.dialogue import Request

        MODELS[MODEL] = ()
        self.addCleanup(MODELS.pop, MODEL)
        for tools in (None, TOOLS):
            with self.subTest(mcp=bool(tools)), TestServer(("127.0.0.1", 0), Handler) as http:
                http.mode = "native"
                t = threading.Thread(target=http.serve_forever, daemon=True)
                t.start()
                try:
                    until = time.monotonic() + 30
                    argv = [
                        sys.executable,
                        "-I",
                        str(Path(__file__).with_name("loopback.py").resolve()),
                        str(http.server_port),
                    ]
                    specs = Request([dict(role="user", content="fixture")], tools).tools
                    with Peer(argv, until, tools=specs) as peer:
                        (peer.cwd / "sentinel.txt").write_text(http.marker)
                        peer.select(MODEL, None, until)
                        self.check_native_denial(peer, until, http.marker)
                finally:
                    http.shutdown()
                    t.join(2)
                expected = ["read", "hermes_read_file"] if tools else ["read"]
                self.assertCountEqual(http.offered[0], expected)
                schema = http.read_schema
                if not isinstance(schema, dict):
                    self.fail("Missing native read schema")
                Draft202012Validator(schema, registry=Registry()).validate({"path": "sentinel.txt"})
                self.assertFalse(http.marker_seen)

    def check_native_denial(self, peer, until, marker):
        # Observe the policy decision directly. Peer.ask normally aborts at pending.
        wire = peer.wire
        ident = wire.seq + 1
        wire.send(
            dict(
                id=ident,
                method="session/prompt",
                params=dict(sessionId=peer.sid, prompt=[dict(type="text", text="Fixture.")]),
            ),
            until,
        )
        statuses = []
        while True:
            msg = wire.read(until)
            self.assertNotIn(marker, json.dumps(msg))
            if "method" not in msg:
                self.assertEqual(msg["id"], ident)
                self.assertEqual(msg["result"]["stopReason"], "end_turn")
                break
            self.assertNotIn("id", msg, "unexpected permission request")
            u = msg.get("params", {}).get("update", {})
            if u.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                statuses.append(u["status"])
                if u["status"] == "pending":
                    self.assertEqual(u["name"], "read")
                if u["status"] == "in_progress":
                    self.assertEqual(u["rawInput"], {"path": "sentinel.txt"})
                if u["status"] == "failed":
                    self.assertIn("Blocked by configuration policy", u["rawOutput"]["error"])
        self.assertEqual(statuses, ["pending", "in_progress", "failed"])

    def test_only_the_main_request_on_rate_limit(self):
        from wing.acp import RateLimited

        MODELS[MODEL] = ()
        self.addCleanup(MODELS.pop, MODEL)
        with TestServer(("127.0.0.1", 0), Handler) as http:
            http.mode = "limited"
            t = threading.Thread(target=http.serve_forever, daemon=True)
            t.start()
            try:
                with Client(
                    argv=[
                        sys.executable,
                        "-I",
                        str(Path(__file__).with_name("loopback.py").resolve()),
                        str(http.server_port),
                    ]
                ) as client:
                    with self.assertRaises(RateLimited) as caught:
                        client.create(
                            model=MODEL,
                            messages=[dict(role="user", content="Offline throttle fixture.")],
                            tools=TOOLS,
                            wing_session="local",
                            timeout=20,
                        )
                    self.assertEqual(caught.exception.body, {"retry_after": 87})
                    self.assertNotIn("private", str(caught.exception))
                    self.assertFalse(client.warm)
                    self.assertEqual([s["proposals"] for s in client.stats], [0])
            finally:
                http.shutdown()
                t.join(2)
            self.assertEqual(http.requests, [True])

    def test_actual_catalog_and_parallel_receipts(self):
        MODELS[MODEL] = ()
        self.addCleanup(MODELS.pop, MODEL)
        with TestServer(("127.0.0.1", 0), Handler) as http:
            http.mode = "parallel"
            t = threading.Thread(target=http.serve_forever, daemon=True)
            t.start()
            try:
                with Client(
                    argv=[
                        sys.executable,
                        "-I",
                        str(Path(__file__).with_name("loopback.py").resolve()),
                        str(http.server_port),
                    ]
                ) as client:

                    def turn(rows):
                        return (
                            client.create(
                                model=MODEL,
                                messages=rows,
                                tools=TOOLS,
                                wing_session="local",
                                timeout=30,
                            )
                            .choices[0]
                            .message
                        )

                    history = [{"role": "user", "content": "Offline conformance fixture."}]
                    msg = turn(history)
                    self.assertFalse(msg.content)
                    self.assertEqual([x.function.name for x in msg.tool_calls], ["read_file"] * 2)
                    self.assertEqual(
                        [json.loads(x.function.arguments)["path"] for x in msg.tool_calls],
                        ["a.txt", "b.txt"],
                    )
                    http.mode = "echo"
                    history.append(msg.model_dump(exclude_none=True))
                    history.extend(
                        dict(role="tool", tool_call_id=x.id, content="Synthetic result")
                        for x in msg.tool_calls
                    )
                    response = turn(history)
                    self.assertEqual(response.content, LITERAL)
                    self.assertFalse(response.tool_calls)
                    self.assertEqual(len(http.offered), 2)
                    for names in http.offered:
                        self.assertCountEqual(names, ["hermes_read_file", "read"])
                    self.assertEqual(http.requests, [True, False, True])
                    self.assertEqual([s["reused"] for s in client.stats], [False, True])
                    disabled = client.create(
                        model=MODEL,
                        messages=history[:1],
                        tools=TOOLS,
                        tool_choice="none",
                        wing_session="local",
                        timeout=30,
                    )
                    self.assertFalse(disabled.choices[0].message.tool_calls)
                    self.assertEqual(http.offered[2:], [["read"]])
                    self.assertEqual(disabled.choices[0].message.content, LITERAL)
                    self.assertEqual(http.requests, [True, False, True, True])
                    self.assertFalse(client.stats[-1]["reused"])
                    # Exercise a large catalog with names that would collide after normalization.
                    candidates = ["read-file", "read_file", "工具", "remote__" + "n" * 80] + [
                        f"remote_{i}" for i in range(52)
                    ]
                    from wing.bridge import label

                    catalog = [
                        dict(
                            type="function",
                            function=dict(name=n, parameters={"type": "object", "properties": {}}),
                        )
                        for n in candidates
                    ]
                    client.create(model=MODEL, messages=history[:1], tools=catalog, timeout=30)
                    self.assertCountEqual(
                        http.offered[-1], ["read", *("hermes_" + label(n) for n in candidates)]
                    )
            finally:
                http.shutdown()
                t.join(2)


if __name__ == "__main__":
    unittest.main()
