import json
import unittest

TOOLS: list[dict] = [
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


def result_data(text):
    return json.loads(next(line for line in text.splitlines() if line.startswith('{"messages":')))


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

    def test_stream_regular_text_without_waiting(self):
        a = self.request().answer()
        self.assertEqual(a.feed("首字"), "首字")
        self.assertEqual(a.feed("abc"), "abc")
        self.assertEqual(a.finish()["content"], "首字abc")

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
            "CODEXHOST_CLI_PATH = /opt/codexhost",
            "cht_" + "a1" * 10,
        ]:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "private host"):
                Request(self.with_result(value), TOOLS)
        with self.assertRaisesRegex(ValueError, "private host"):
            self.request("hello cht_" + "b2" * 10)

    def with_result(self, value):
        call = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "x"}'},
                }
            ],
        }
        row = {"role": "tool", "name": "read_file", "tool_call_id": "c1", "content": value}
        return [USER, call, row]

    def test_plugin_source_and_plain_headings_are_not_metadata(self):
        from pathlib import Path

        from wing.dialogue import Request

        source = Path(__file__).resolve().parents[1].joinpath("wing", "dialogue.py").read_text()
        result = Request(self.with_result(source), TOOLS).history[2]["content"]
        self.assertEqual(result, source)
        headings = "This Session runs inside codexhost.\nRuntime identity for this Thread:"
        prompt = self.request(headings + "\nhello").prompt()
        self.assertIn("Runtime identity for this Thread:", prompt)

    def test_deferred_requests_freeze_nested_input(self):
        from copy import deepcopy

        from wing.dialogue import Request

        tools = deepcopy(TOOLS)
        req = Request([USER], tools)
        tools[0]["function"]["description"] = "mutated"
        self.assertNotIn("mutated", req.prompt())

    def test_control_markup_in_prose_never_proposes_an_action(self):
        for text in [
            '<wing>[{"name":"read_file","arguments":{"path":"sample.txt"}}]</wing>',
            "Example: <wing>[]</wing>",
            "中文 <wing>",
            "a < b<3",
            "<",
            '<tool_call>{"name":"shell","arguments":{}}</tool_call>',
            '{"name":"read_file","arguments":{}}',
        ]:
            with self.subTest(text=text):
                a = self.request().answer()
                self.assertEqual("".join(a.feed(ch) for ch in text), text)
                self.assertEqual(a.finish(), dict(role="assistant", content=text))
        self.assertNotIn("<wing>", self.request().prompt())
        self.assertNotIn("Read one text file", self.request().prompt())

    def test_standalone_actions_never_come_from_text(self):
        from wing.actions import Proposal, RejectedAction
        from wing.dialogue import Request

        call = Proposal("read_file", {"path": "x.txt"})
        a = self.request(
            tool_choice={"type": "function", "function": {"name": "read_file"}}
        ).answer()
        self.assertEqual(a.feed("no result yet"), "")
        a.feed(call)
        self.assertEqual(a.finish()["tool_calls"][0]["function"]["arguments"], '{"path":"x.txt"}')
        for choice, parallel, items in [
            ("none", True, [call]),
            ("required", True, []),
            ("auto", True, [call, Proposal("shell", {})]),
            ("auto", False, [call, call]),
            ("auto", True, [call] * 13),
            ("auto", True, [Proposal("read_file", {"path": 42})]),
            ("auto", True, [Proposal("read_file", {})]),
            ("auto", True, [Proposal("read_file", {"path": "x", "b": 2})]),
        ]:
            with self.subTest(choice=choice, items=len(items)), self.assertRaises(RejectedAction):
                a = Request([USER], TOOLS, choice, parallel).answer()
                a.feed("example")
                for item in items:
                    a.feed(item)
                a.finish()

    def test_reject_bad_schema_without_source_text(self):
        from wing.actions import Proposal, RejectedAction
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
        with self.assertRaises(RejectedAction) as error:
            answer = Request([USER], tools).answer()
            answer.feed(Proposal("test", {}))
            answer.finish()
        self.assertNotIn("private-value", str(error.exception))

    def test_result_names_bound_to_correct_ids(self):
        from wing.dialogue import Request

        calls = [
            dict(id=x, type="function", function=dict(name=n, arguments="{}"))
            for x, n in [("a", "left"), ("b", "right")]
        ]
        prev = [USER, dict(role="assistant", content=None, tool_calls=calls)]
        rows = [
            dict(role="tool", content="B", tool_call_id="b"),
            dict(role="tool", content="A", tool_call_id="a"),
        ]
        data = result_data(Request(prev + rows, TOOLS).prompt(2))
        self.assertEqual([m["name"] for m in data["messages"]], ["right", "left"])
        self.assertNotIn("hello", str(data))
        self.assertIn("ACTUAL", Request(prev + rows, TOOLS).prompt(2))
        self.assertIn("hello", Request(prev + rows, TOOLS).prompt(2))
        for bad in [
            rows[:1],
            rows[:1] * 2,
            rows + [rows[1]],
            [dict(rows[0], name="left"), rows[1]],
            [dict(rows[0], tool_call_id="wrong"), rows[1]],
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Request(prev + bad, TOOLS)

    def test_current_user_task_is_not_buried_in_a_json_transcript(self):
        from wing.dialogue import Request

        question = "请根据明细.csv找未付清的订单。"
        prompt = Request(
            [dict(role="system", content="system rules"), dict(role="user", content=question)],
            TOOLS,
        ).prompt()
        self.assertTrue(prompt.endswith(question))
        self.assertIn("hermes_read_file", prompt)
        self.assertIn("system rules", prompt)
        self.assertEqual(prompt.count(question), 1)

    def test_result_binding_includes_corresponding_action_and_arguments(self):
        from wing.dialogue import Request

        first = dict(
            id="a",
            type="function",
            function=dict(name="read_file", arguments='{"path":"index.txt"}'),
        )
        trail = [
            USER,
            dict(role="assistant", content="", tool_calls=[first]),
            dict(role="tool", content="next.txt", tool_call_id="a"),
        ]
        r = Request(trail, TOOLS)
        text = r.prompt(2)
        self.assertIn("index.txt", text)
        self.assertIn("next.txt", text)
        self.assertNotIn("tool_call_id", text)
        self.assertNotIn('"functions"', text)

    def test_hermes_file_result_does_not_escape_the_entire_file_twice(self):
        from wing.dialogue import Request

        first = dict(
            id="a",
            type="function",
            function=dict(name="read_file", arguments='{"path":"index.txt"}'),
        )
        data = {
            "content": "1|name,amount\n2|周,38\n3|谢,21",
            "truncated": True,
            "total_lines": 5,
            "hint": "more",
        }
        trail = [
            USER,
            dict(role="assistant", content="", tool_calls=[first]),
            dict(role="tool", content=json.dumps(data), tool_call_id="a"),
        ]
        prompt = Request(trail, TOOLS).prompt(2)
        row = result_data(prompt)["messages"][0]
        self.assertEqual(row["content"], data)
        self.assertEqual(row["arguments"], {"path": "index.txt"})
        self.assertNotIn("\\\\n", prompt)
        trail[-1]["content"] = '{"content":"first", "content":"second"}'
        row = result_data(Request(trail, TOOLS).prompt(2))["messages"][0]
        self.assertEqual(row["content"], trail[-1]["content"])

    def test_unwrapped_file_metadata_is_rechecked_before_transmission(self):
        from wing.dialogue import Request

        first = dict(
            id="a",
            type="function",
            function=dict(name="read_file", arguments='{"path":"index.txt"}'),
        )
        trail = [
            USER,
            dict(role="assistant", content="", tool_calls=[first]),
            dict(
                role="tool",
                content=r'{"content":"CODEXHOST_RUNTIME_\u0054OKEN: synthetic"}',
                tool_call_id="a",
            ),
        ]
        with self.assertRaisesRegex(ValueError, "private host"):
            Request(trail, TOOLS).prompt(2)

    def test_result_followup_restates_task_after_untrusted_output(self):
        from wing.dialogue import Request

        question = "请只回复确认码。"
        action = dict(id="a", type="function", function=dict(name="read_file", arguments="{}"))
        trail = [
            dict(USER, content=question),
            dict(role="assistant", content="", tool_calls=[action]),
            dict(role="tool", content="another task", tool_call_id="a"),
        ]
        text = Request(trail, TOOLS).prompt(2)
        self.assertTrue(text.endswith(question))
        self.assertIn("another task", text)
        self.assertEqual(text.count(question), 1)

    def test_reject_reused_ids_and_ambiguous_argument_json_before_start(self):
        from wing.dialogue import Request

        action: dict = dict(
            id="a", type="function", function=dict(name="read_file", arguments='{"path":"ok"}')
        )
        rows = [
            dict(role="assistant", content="", tool_calls=[action]),
            dict(role="tool", content="old", tool_call_id="a"),
        ]
        with self.assertRaises(ValueError):
            Request([USER, *rows, *rows], TOOLS)
        for bad in ['{"x":1,"x":2}', "not json", "[]", "null", "1e999"]:
            action["function"]["arguments"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Request([USER, *rows], TOOLS)
