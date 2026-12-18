"""Exercise real OpenCode ACP + MCP against a scripted loopback transport.

This is a protocol conformance test, not inference. It uses a temporary HOME,
explicitly denies every provider except the loopback one, and never opens a
Hermes workspace. No code from this file ships in the installed provider.
"""

import json
import sys
import threading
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


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        assert isinstance(self.server, TestServer)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = [x["function"]["name"] for x in body.get("tools", [])]
        active = bool(names) and body.get("tool_choice") != "none"
        if active:
            self.server.offered.append(names)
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

        if active and self.server.mode == "parallel":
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
    def test_actual_catalog_and_parallel_receipts(self):
        MODELS[MODEL] = ()
        self.addCleanup(MODELS.pop, MODEL)
        with TestServer(("127.0.0.1", 0), Handler) as http:
            http.offered = []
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
                    self.assertEqual(http.offered, [["hermes_read_file"]] * 2)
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
                    self.assertEqual(http.offered[2:], [])
                    self.assertEqual(disabled.choices[0].message.content, "Not the actual result.")
                    self.assertEqual(len(http.offered), 2)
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
                        http.offered[-1], ["hermes_" + label(n) for n in candidates]
                    )
            finally:
                http.shutdown()
                t.join(2)


if __name__ == "__main__":
    unittest.main()
