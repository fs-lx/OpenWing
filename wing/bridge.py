"""A private, proposal-only MCP server and its parent-side receipt verifier.

Invoked by OpenCode with isolated Python and no site packages. There is no
Hermes import, network listener, file-tool implementation or command dispatch.
Only fixed paths in the private workspace are accessed by the server.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from pathlib import Path

MAX = 4 << 20
PREFIX = "hermes_"
NOTICE = "Pending Hermes execution."


def dump(obj):
    return json.dumps(
        obj, separators=(",", ":"), ensure_ascii=False, sort_keys=True, allow_nan=False
    ).encode()


def label(name):
    # Avoid collisions after MCP normalization or provider truncation.
    if re.fullmatch("[A-Za-z0-9_]{1,57}", name):
        return name
    stem = re.sub("[^A-Za-z0-9_]", "_", name)[:40]
    return stem + "_" + hashlib.sha256(name.encode()).hexdigest()[:16]


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Turn:
    def __init__(self, directory, session_hash, key):
        self.directory = directory
        self.session_hash = session_hash
        self.key = key

    def _marker(self, name, args):
        signature = hmac.digest(self.key, dump([self.session_hash, name, args]), "sha256").hex()
        return self.directory / ("ack-" + signature)

    def seal(self):
        # Once ACP ends, no new proposal should be accepted for this turn.
        (self.directory / "turn").unlink()
        return not any(self.directory.glob("ack-*"))

    def sign(self, name, args):
        # Keep proof out of the model context. A filename never contains raw input.
        self._marker(name, args).touch(mode=0o600, exist_ok=False)
        return NOTICE

    def check(self, name, args, text):
        if text != NOTICE:
            return False
        try:
            self._marker(name, args).unlink()
        except FileNotFoundError:
            return False
        return True


def closed_policy():
    # OpenCode 2.5.1 can return free-limit when read is hidden (upstream #51241).
    # Keep the official approval mode, never allow. The independent tool.use
    # deny overrides ask and saved approvals; ACP also rejects any native call.
    return dict(
        permissions=[
            dict(action="*", resource="*", effect="deny"),
            dict(action="read", resource="*", effect="ask"),
        ],
        agents={"build": {"steps": 2}},
        policies=[
            dict(action=k, resource="*", effect="deny")
            for k in ("tool.use", "plugin.use", "mcp.use", "skill.use", "websearch.use")
        ],
    )


class Channel:
    def __init__(self, directory, specs):
        self.directory = directory
        self.names = {PREFIX + label(name): name for name in specs}
        if not specs or len(self.names) != len(specs):
            raise ValueError("OpenWing: ambiguous tool names")
        catalog = []
        for wire, name in self.names.items():
            desc = specs[name].get("description") or name
            schema = specs[name].get("parameters", {"type": "object", "properties": {}})
            if schema.get("type", "object") != "object":
                raise ValueError("OpenWing: expected object schema")
            catalog.append(
                dict(
                    name=wire[len(PREFIX) :],
                    description=f"{name}: {desc}",
                    inputSchema={"type": "object", **schema},
                )
            )
        body = dump(catalog)
        if len(body) > MAX:
            raise ValueError("OpenWing: tool catalog too large")
        (directory / "catalog.json").write_bytes(body)

    def config(self):
        rules = closed_policy()
        permissions, policies = rules["permissions"], rules["policies"]
        policies.append(dict(action="mcp.use", resource="hermes", effect="allow"))
        for name in self.names:
            permissions.append(dict(action=name, resource="*", effect="allow"))
            policies.append(dict(action="tool.use", resource=name + ":*", effect="allow"))
        server = dict(
            type="local",
            command=[
                sys.executable,
                "-I",
                "-S",
                str(Path(__file__).resolve()),
                str(self.directory),
            ],
            protocol="legacy",
            codemode=False,
        )
        files = "For file reads use hermes_read_file. " if "hermes_read_file" in self.names else ""
        rules["agents"]["build"]["system"] = (
            "Use only the available hermes_ functions for actions. "
            f"{files}The native read tool is blocked by policy. No local actions. "
            "Respond directly in the user language. A pending request is not a result. "
            "Stop after submitting; the next message contains actual results."
        )
        rules["mcp"] = {"servers": {"hermes": server}}
        return rules

    def ready(self):
        return (self.directory / "ready").is_file()

    def turn(self, sid):
        t = Turn(self.directory, digest(sid), secrets.token_bytes(32))
        tmp = self.directory / "turn.new"
        tmp.write_bytes(dump([t.session_hash, t.key.hex()]))
        os.replace(tmp, self.directory / "turn")
        return t


def handle(directory, tools, method, params):
    if method == "initialize":
        return dict(
            protocolVersion=params["protocolVersion"],
            capabilities={"tools": {}},
            serverInfo={"name": "OpenWing proposals", "version": "0.2.2"},
        )
    if method == "ping":
        return {}
    if method == "tools/list":
        (directory / "ready").touch()
        return {"tools": tools}
    if method == "tools/call":
        sid = params["_meta"]["ai.opencode/sessionID"]
        name = params["name"]
        args = params.get("arguments", {})
        session_hash, key = json.loads((directory / "turn").read_bytes())
        if (
            not isinstance(sid, str)
            or not sid
            or digest(sid) != session_hash
            or not isinstance(args, dict)
            or not any(x["name"] == name for x in tools)
        ):
            raise ValueError("unknown tool or session")
        banner = Turn(directory, session_hash, bytes.fromhex(key)).sign(PREFIX + name, args)
        return {"content": [{"type": "text", "text": banner}]}
    raise NotImplementedError


def serve(directory):
    tools = json.loads((directory / "catalog.json").read_bytes())
    while True:
        line = sys.stdin.buffer.readline(MAX + 1)
        if not line or len(line) > MAX:
            return
        msg = json.loads(line)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return
        if "id" not in msg:
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        try:
            reply["result"] = handle(directory, tools, msg["method"], msg.get("params", {}))
        except NotImplementedError:
            reply["error"] = dict(code=-32601, message="Unsupported")
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            reply["error"] = dict(code=-32602, message="Invalid proposal")
        sys.stdout.buffer.write(dump(reply) + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
