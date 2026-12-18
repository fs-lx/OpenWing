import json
import unittest

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read one text file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    }
]
USER = {"role": "user", "content": "hello"}
HEADER = "[Host interface: GUI]\nThis Session runs inside codexhost.\nRuntime identity for this Thread:\n- CODEXHOST_RUNTIME_TOKEN: synthetic\n(end of codexhost delegation note; the user's message follows)\n\n"


class Dialogue(unittest.TestCase):
    def request(self, content="hello", **kw):
        from wing.dialogue import Request

        return Request([dict(USER, content=content)], TOOLS, **kw)

    def test_host_envelope_omitted_and_leaks_fail_closed(self):
        r = self.request(HEADER + "你好")
        self.assertIn("你好", r.prompt())
        self.assertNotIn("synthetic", r.prompt())
        self.assertNotIn("Host interface", r.prompt())
        for x in [
            HEADER.split("(end")[0],
            "CODEXHOST_RUNTIME_TOKEN=synthetic",
            HEADER + "CODEXHOST_RUNTIME_TOKEN: synthetic",
            [{"type": "image_url", "image_url": {"url": "data:image/png"}}],
        ]:
            with self.assertRaises(ValueError):
                self.request(x).prompt()
        with self.assertRaises(ValueError):
            self.request("ok", tool_choice="invalid").prompt()

    def test_message_parts_and_none(self):
        r = self.request(
            [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}], tool_choice="none"
        )
        self.assertIn("onetwo", r.prompt())
        self.assertNotIn("read_file", r.prompt())

    def test_no_partial_tool_release(self):
        r = self.request()
        answer = r.answer()
        call = {"name": "read_file", "arguments": {"path": "x.txt"}}
        text = "  <wing>" + json.dumps([call, call]) + "</wing>"
        for ch in text:
            self.assertEqual(answer.feed(ch), "")
        row = answer.finish()
        calls = row["tool_calls"]
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        self.assertEqual(calls[1]["function"]["arguments"], '{"path":"x.txt"}')
        self.assertIn("<wing>", r.prompt())
        self.assertNotIn("hello", r.prompt(1))

    def test_stream_regular_text_without_waiting(self):
        a = self.request().answer()
        self.assertEqual(a.feed("首字"), "首字")
        self.assertEqual(a.feed("abc"), "abc")
        self.assertEqual(a.finish()["content"], "首字abc")

    def test_reject_invalid_tool_batch_or_policy(self):
        good = '{"name":"read_file","arguments":{"path":"a"}}'
        for body in [
            "[]",
            "[{}]",
            "[" + good + ",{}]",
            "[" + good.replace('"a"', "42") + "]",
            "[" + good.replace('"a"', '"b","path":"a"') + "]",
            "[" + good.replace("read_file", "shell") + "]",
            "[" + good.replace('"a"', "NaN") + "]",
        ]:
            with self.subTest(body=body), self.assertRaises(ValueError):
                a = self.request().answer()
                a.feed("<wing>" + body + "</wing>")
                a.finish()
        block = "<wing>[" + good + "]</wing>"
        for s, kw in [
            ("", {}),
            (block[:-1], {}),
            (block + "ok", {}),
            ("text " + block, {}),
            (block, {"tool_choice": "none"}),
            ("ok", {"tool_choice": "required"}),
            (block, {"tool_choice": {"type": "function", "function": {"name": "x"}}}),
        ]:
            with self.subTest(s=s, kw=kw), self.assertRaises(ValueError):
                a = self.request(**kw).answer()
                a.feed(s)
                a.finish()

    def test_malformed_policy_and_metadata_in_any_role(self):
        from wing.dialogue import Request

        for choice in [
            {"type": "file", "function": {"name": "read_file"}},
            {"type": "function", "function": None},
            {},
            "",
        ]:
            with self.subTest(choice=choice), self.assertRaises(ValueError):
                self.request(tool_choice=choice)
        for value in [
            '{"CODEXHOST_RUNTIME_TOKEN":"synthetic"}',
            "CODEXHOST_RUNTIME_ENDPOINT: synthetic",
            "This Session runs inside codexhost.\nRuntime identity for this Thread:",
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                Request([USER, dict(role="tool", content=value, tool_call_id="x")], TOOLS)
        with self.assertRaises(ValueError):
            self.request("This Session runs inside codexhost.\npartial")

    def test_deferred_requests_freeze_nested_input(self):
        from copy import deepcopy

        from wing.dialogue import Request

        tools = deepcopy(TOOLS)
        req = Request([USER], tools)
        tools[0]["function"]["description"] = "mutated"
        self.assertNotIn("mutated", req.prompt())

    def test_reject_bad_schema_without_source_text(self):
        from wing.dialogue import Request

        tools = [
            {
                "type": "function",
                "function": {
                    "name": "test",
                    "parameters": {"$ref": "https://example.invalid/private-value"},
                },
            }
        ]
        with self.assertRaises(ValueError) as error:
            answer = Request([USER], tools).answer()
            answer.feed('<wing>[{"name":"test","arguments":{}}]</wing>')
            answer.finish()
        self.assertNotIn("private-value", str(error.exception))

    def test_reserved_openers_held_even_after_prose(self):
        for i in range(7):
            a = self.request().answer()
            parts = ["ok <wing>"[: 3 + i], "ok <wing>"[3 + i :] + "[{}]</wing>"]
            emitted = []
            with self.assertRaises(ValueError):
                for text in parts:
                    emitted.append(a.feed(text))
                a.finish()
            self.assertNotIn("<wing>", "".join(emitted))

    def test_less_than_and_punctuation(self):
        a = self.request().answer()
        self.assertEqual(a.feed("a <") + a.feed(" b<3"), "a < b<3")
        self.assertEqual(a.finish()["content"], "a < b<3")
        a = self.request().answer()
        self.assertEqual(a.feed("<"), "")
        self.assertEqual(a.finish()["content"], "<")

    def test_batch_limit_and_forced_choice(self):
        single = {"name": "read_file", "arguments": {"path": "字"}}
        a = self.request(
            tool_choice={"type": "function", "function": {"name": "read_file"}}
        ).answer()
        a.feed("<wing>" + json.dumps([single]) + "</wing>")
        self.assertEqual(a.finish()["tool_calls"][0]["function"]["name"], "read_file")
        from wing.dialogue import Request

        for parallel, count in [(False, 2), (True, 13)]:
            a = Request([USER], TOOLS, parallel=parallel).answer()
            with self.assertRaises(ValueError):
                a.feed("<wing>" + json.dumps([single] * count) + "</wing>")
                a.finish()
