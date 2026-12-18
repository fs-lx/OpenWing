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
            update("tool_call", status="pending")
        if case == "running":
            update("tool_call", status="in_progress")
        if case == "redirect":
            update("config_option_update", **{"configOptions": []})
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
        if case == "tiny":
            say("<")
        elif case == "pair":
            import re

            data = json.loads(text.split("\n")[-1])
            last = data["messages"][-1]["content"]
            target = re.search(r'/[^\s"\\]+\.txt', last)
            if target:
                say(
                    "<wing>"
                    + json.dumps([dict(name="read_file", arguments={"path": target[0]})])
                    + "</wing>"
                )
            else:
                answer = re.search(r"WING-[0-9a-f]{20}", last)[0]
                say(answer[:5])
                say(answer[5:])
        elif case in ("tool", "reuse", "tool-cancelled"):
            if count == 0:
                assert "functions" in text
                say("<win")
                say('g>[{"name":"read_file","arguments":{"path":"route"}}]</wing>')
            else:
                assert "functions" not in text and "route" not in text
                say("next")
                say(str(count))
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
