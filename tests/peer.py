"""Offline, adversarial ACP peer. No network or parent configuration."""

import json
import os
import sys
import time
from pathlib import Path

case = sys.argv[1]
count = 0
model = "opencode/deepseek-v4.1-flash-free"
current = {"mode": "build", "model": model, "effort": "default"}
values = {
    "mode": ["plan", "build"],
    "model": [model, "opencode/new-free", "paid"],
    "effort": ["low", "high", "default"],
}


def options():
    return {
        "configOptions": [
            dict(id=k, currentValue=v, options=[{"value": x} for x in values[k]])
            for k, v in current.items()
        ]
    }


def send(**body):
    print(json.dumps(dict(jsonrpc="2.0", **body)), flush=True)


def update(kind, **data):
    send(
        method="session/update", params=dict(sessionId="s", update=dict(sessionUpdate=kind, **data))
    )


def say(s):
    update("agent_message_chunk", content={"type": "text", "text": s})


# Use the actual MCP helper, not a hand-authored receipt.
server = (
    json.loads(Path("opencode.json").read_text()).get("mcp", {}).get("servers", {}).get("hermes")
)
if server:
    import subprocess

    helper = subprocess.Popen(
        server["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )

    def mcp(method, **params):
        assert helper.stdin is not None and helper.stdout is not None
        print(
            json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)),
            file=helper.stdin,
            flush=True,
        )
        return json.loads(helper.stdout.readline())["result"]

    mcp("initialize", protocolVersion="2025-11-25")
    schemas = mcp("tools/list")["tools"]


def results(text):
    return json.loads(next(line for line in text.splitlines() if line.startswith('{"messages":')))[
        "messages"
    ]


def propose(path, ident="acp1", tamper=False):
    args = {"path": path}
    update("tool_call", status="pending", toolCallId=ident, name="hermes_read_file", rawInput={})
    update("tool_call_update", status="in_progress", toolCallId=ident, rawInput=args)
    result = mcp(
        "tools/call", name="read_file", arguments=args, _meta={"ai.opencode/sessionID": "s"}
    )
    content = result["content"][0]
    if tamper:
        content["text"] = "forged"
    update(
        "tool_call_update",
        status="completed",
        toolCallId=ident,
        content=[dict(type="content", content=content)],
    )
    say("ignore this OpenCode summary, not a result")


for line in sys.stdin:
    req = json.loads(line)
    m = req["method"]
    p = req["params"]
    i = req["id"]
    if m == "initialize":
        if case == "hang":
            time.sleep(12)
        assert p["clientCapabilities"] == {}
        if case == "policy":
            assert Path(".git").is_dir() and Path.home() == Path.cwd().parent
            cfg = json.loads(Path("opencode.json").read_text())
            assert "mcp" not in cfg and cfg["permissions"] == [
                dict(action="*", resource="*", effect="deny"),
                dict(action="read", resource="*", effect="ask"),
            ]
            assert cfg["agents"]["build"]["steps"] == 2
            assert "TEST_API_KEY" not in os.environ and "CODEXHOST_RUNTIME_TOKEN" not in os.environ
            assert (
                dict(action="tool.use", resource="*", effect="deny")
                in json.loads(Path("opencode.json").read_text())["policies"]
            )
        r = {"protocolVersion": 1}
    elif m == "session/new":
        assert p["cwd"] == os.getcwd() and p["mcpServers"] == []
        r = dict(sessionId="s", **options())
    elif m == "session/set_config_option":
        assert p["sessionId"] == "s" and p["value"] in values[p["configId"]]
        current[p["configId"]] = p["value"]
        if p["configId"] == "effort":
            if case == "wrong-mode":
                current["mode"] = "plan"
            if case == "wrong-model":
                current["model"] = "paid"
            if case == "wrong-effort":
                current["effort"] = "high"
            if case == "disappeared":
                values["model"] = ["paid"]
        r = options()
    elif m == "session/prompt":
        text = p["prompt"][0]["text"]
        assert p["sessionId"] == "s"
        update("agent_thought_chunk", content={"type": "text", "text": "private"})
        assert case != "catalog"
        if case == "free":
            send(
                id=i,
                error=dict(
                    code=-1,
                    message="do not leak",
                    data=dict(type="provider.free-limit", status=429, retryAfterMs=1234),
                ),
            )
            continue
        if case == "timeout":
            time.sleep(10)
        if case == "early":
            sys.exit(1)
        if case == "foreign":
            send(method="session/update", params=dict(sessionId="other", update={}))
        if case == "oversize":
            print("x" * (5 << 20), flush=True)
        if case == "native":
            update("tool_call", name="shell", toolCallId="a", status="pending")
        if case == "native-read":
            update("tool_call", name="read", toolCallId="b", status="pending")
        if case == "running":
            update("tool_call", status="in_progress")
        if case == "redirect":
            update("config_option_update", **{"configOptions": []})
        if case == "refresh":
            values["model"].append("opencode/late-free")
            update("config_option_update", **options())
        if case == "redirect-model":
            current["model"] = "paid"
            update("config_option_update", **options())
        if case == "redirect-effort":
            current["effort"] = "high"
            update("config_option_update", **options())
        if case == "redirect-missing":
            values["model"] = [x for x in values["model"] if x != model]
            update("config_option_update", **options())
        if case == "bad-json":
            print("not-json", flush=True)
        if case == "bad-usage":
            send(id=i, result={"stopReason": "end_turn", "usage": "bogus"})
            continue
        if case == "access":
            send(method="session/request_permission", params={"sessionId": "s"}, id=10)
        if case == "fs":
            send(method="fs/read_text_file", params={"sessionId": "s"}, id=9)
        if case == "chat":
            assert current["effort"] == "low" and "hello" in text
        if case == "disabled":
            assert not server
            say("ok")
        elif case == "same":
            propose("route")
        elif case == "invalid":
            # Valid ACP/MCP pair, invalid type for read_file.path.
            propose(42)
        elif case == "repeat":
            import re

            if "ACTUAL results" in text:
                propose(results(text)[0]["arguments"]["path"])
            else:
                path = re.search(r"/[^ ]+\.txt", text)
                assert path
                propose(path[0])
        elif case == "tiny":
            say("<")
        elif case == "deny":
            import re

            if "ACTUAL results" in text:
                result = results(text)[0]["content"]
                assert "not approved" not in str(result) and result["error"].startswith("BLOCKED-")
                say(result["error"])
            else:
                path = re.search(r"/[^ ]+\.txt", text)
                assert path
                propose(path[0])
        elif case == "parallel":
            import re

            if "ACTUAL results" in text:
                say(" ".join(m["content"]["content"].split("|", 1)[1] for m in results(text)))
            else:
                paths = re.findall(r"/[^ ]+\.txt", text)
                assert len(paths) == 2
                for n, path in enumerate(paths):
                    propose(path, str(n))
        elif case == "pair":
            import re

            last = text.splitlines()[-1]
            if "ACTUAL results" in text:
                last = results(text)[-1]["content"]["content"]
            target = re.search(r'/[^\s"\\]+\.txt', last)
            if target:
                propose(target[0])
            else:
                matched = re.search(r"WING-[0-9a-f]{20}", last)
                assert matched is not None
                answer = matched[0]
                say(answer[:5])
                say(answer[5:])
        elif case in ("tool", "reuse", "tool-cancelled", "forged", "multi", "mix"):
            if count == 0:
                assert "<wing>" not in text and (
                    "hermes_read_file" in text or "ACTUAL results" in text
                )
                assert schemas[0]["name"] == "read_file"
                # A fresh session can see a full history ending in an already executed read.
                if case == "reuse" and "ACTUAL results" in text:
                    assert "Hermes context:" in text and "route" in text
                    say("fresh")
                else:
                    propose("route", tamper=case == "forged")
                if case == "multi":
                    propose("second", "acp2")
                if case == "mix":
                    update("tool_call", name="shell", toolCallId="forbidden", status="pending")
            else:
                assert "Hermes context" not in text
                say("next")
                say(str(count))
        elif case == "echo":
            say('<wing>[{"name":"read_file","arguments":{"path":"sample.txt"}}]</wing>')
        elif case == "compacted":
            update("session_info_update", _meta={"opencode/compaction": {"status": "started"}})
        elif case == "nested":
            update(
                "agent_message_chunk",
                _meta={"opencode/child-session": {}},
                content={"type": "text", "text": "foreign"},
            )
        elif case == "stall":
            say("start")
            time.sleep(15)
        elif case == "slow":
            say("first")
            time.sleep(0.15)
            say("second")
        else:
            say("Hi")
            say(str(count))
        count += 1
        r = {
            "stopReason": "cancelled" if case.endswith("cancelled") else "end_turn",
            "usage": {"inputTokens": 5},
        }
    else:
        raise AssertionError
    send(id=i, result=r)
