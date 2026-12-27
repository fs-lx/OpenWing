"""OpenCode v2. Only the proposal MCP is allowed; no client filesystem or terminal."""

import re
import time
from contextlib import AbstractContextManager

from . import catalog
from .actions import Batch, RejectedAction
from .wire import Failure, Wire


def option(data, key):
    rows = data.get("configOptions")
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise Failure("OpenWing: missing ACP options")
    found = [x for x in rows if x.get("id") == key]
    if not found and key == "effort":
        return None, []
    if len(found) != 1 or not isinstance(found[0].get("options"), list):
        raise Failure("OpenWing: ambiguous ACP options")
    return found[0].get("currentValue"), [
        x.get("value") for x in found[0]["options"] if isinstance(x, dict)
    ]


def selected(data):
    """Values pinned during a prompt; catalog lists may churn, these may not."""
    return [option(data, key)[0] for key in ("mode", "model", "effort")]


class RateLimited(Failure):
    """Safe quota/rate failure for Hermes. Never expose raw diagnostics or response headers."""

    status_code = 429

    def __init__(self, free, delay_ms, quota=False):
        self.body = {}
        hint = "not retried automatically" if quota else "wait before trying again"
        # Drop bogus durations rather than publishing a misleading earlier time.
        if type(delay_ms) is int and 0 < delay_ms <= 366 * 86_400_000:
            seconds = (delay_ms + 999) // 1000
            self.body["retry_after"] = seconds
            hint = f"suggested wait: {seconds}s (not a guaranteed reset)"
        if quota:
            # ACP -32003: terminal provider.quota, not a per-request free allowance.
            super().__init__(f"OpenWing: OpenCode quota exhausted (provider.quota); {hint}")
            return
        reason = (
            "free allowance limit on this request (provider.free-limit); account quota unknown"
            if free
            else "rate limit on this request"
        )
        super().__init__(f"OpenWing: OpenCode {reason} (429); {hint}")


def reject(error):
    # RPC failure: data.errorName. Retry notification: error.type. Do not
    # search serialized bodies: an unrelated retryAfterMs can contain "429".
    outer = error if isinstance(error, dict) else {}
    detail = outer.get("data") or outer.get("error")
    info = detail if isinstance(detail, dict) else outer
    kind = info.get("errorName") or info.get("type")
    status = info.get("status", outer.get("status"))
    message = info.get("message") or outer.get("message")
    text = message.lower() if isinstance(message, str) else ""
    # OpenCode 2.6.7 reports terminal provider.quota as ACP -32003 / "Quota exceeded".
    # Handle it before the 429 gate: quota errors may carry a non-429 status.
    quota = (
        kind == "provider.quota"
        or outer.get("code") == -32003
        or bool(re.search(r"\bquota exceeded\b", text))
    )
    if quota:
        raise RateLimited(False, info.get("retryAfterMs"), quota=True)
    if status in (None, 429, "429"):
        free = kind == "provider.free-limit" or bool(
            re.search(r"\b(?:free usage limit|provider\.free-limit)\b", text)
        )
        if (
            free
            or status is not None
            or kind == "provider.rate-limit"
            or outer.get("code") == 429
            or re.search(r"\b(?:rate limit|provider\.rate-limit)\b|^429\b", text)
            or re.search(r"\b(?:http(?:/\d+(?:\.\d+)?)?|status(?:\s+code)?:?)\s+429\b", text)
        ):
            raise RateLimited(free, info.get("retryAfterMs"))
    raise Failure("OpenWing: ACP rejected request")


class Peer(AbstractContextManager):
    def __init__(self, argv, until, owner=None, tools=None):
        self.wire = Wire(argv, tools)
        self.batch = None
        self.cwd = self.wire.cwd
        self.sid = None
        try:
            if owner is not None:
                owner.peer = self
                if owner.cancelled.is_set():
                    raise Failure("OpenWing: interrupted")
            info = self._call(
                "initialize",
                until,
                protocolVersion=1,
                clientCapabilities={},
                clientInfo={"name": "openwing", "version": "0.2.3"},
            )
            if info.get("protocolVersion") != 1:
                raise Failure("OpenWing: unsupported ACP")
            self.config = self._call("session/new", until, cwd=str(self.cwd), mcpServers=[])
            self.sid = self.config.get("sessionId")
            if not isinstance(self.sid, str) or not self.sid:
                raise Failure("OpenWing: no session")
            if option(self.config, "mode")[0] != "build":
                self._set("mode", "build", until)
            self.models = catalog.available(option(self.config, "model")[1])
        except BaseException:
            self.close()
            raise

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.wire.close()

    def _rpc(self, method, until, **params):
        self.wire.seq += 1
        i = self.wire.seq
        if self.sid:
            params["sessionId"] = self.sid
        self.wire.send(dict(method=method, id=i, params=params), until)
        while True:
            msg = self.wire.read(until)
            if "method" not in msg:
                if "error" in msg:
                    reject(msg["error"])
                if (
                    type(msg.get("id")) is not int
                    or msg["id"] != i
                    or not isinstance(msg.get("result"), dict)
                ):
                    raise Failure("OpenWing: ACP rejected request")
                yield msg["result"]
                return
            if "id" in msg:
                reply = (
                    {"result": {"outcome": {"outcome": "cancelled"}}}
                    if msg["method"] == "session/request_permission"
                    else {"error": {"code": -32601, "message": "Denied"}}
                )
                self.wire.send(dict(id=msg["id"], **reply), until)
                raise RejectedAction("OpenWing: server request denied")
            if msg["method"] != "session/update":
                continue
            data = msg.get("params")
            if (
                not isinstance(data, dict)
                or data.get("sessionId") != self.sid
                or not isinstance(data.get("update"), dict)
            ):
                raise Failure("OpenWing: invalid session update")
            u = data["update"]
            kind = u.get("sessionUpdate")
            meta = u.get("_meta") or {}
            if (
                not isinstance(meta, dict)
                or "opencode/child-session" in meta
                or "opencode/compaction" in meta
            ):
                raise RejectedAction("OpenWing: unexpected child or compaction update")
            if meta.get("opencode/retry"):
                reject(meta["opencode/retry"])
            if kind == "agent_message_chunk" and method == "session/prompt":
                c = u.get("content")
                if (
                    not isinstance(c, dict)
                    or c.get("type") != "text"
                    or not isinstance(c.get("text"), str)
                ):
                    raise Failure("OpenWing: non-text reply")
                # OpenCode may summarize the submission. It has no real tool result.
                if not self.batch or not self.batch.calls:
                    yield c["text"]
            elif kind in ("tool_call", "tool_call_update"):
                if u.get("name") == "read":
                    raise RejectedAction("OpenWing: native read blocked; no Hermes action released")
                if not self.batch or method != "session/prompt":
                    raise RejectedAction("OpenWing: native tool blocked")
                self.batch.event(u)
            elif kind == "config_option_update" and method == "session/prompt":
                # OpenCode also announces catalog refreshes (new or renamed models, modes)
                # this way after model.updated/provider.updated. Accept list churn while the
                # pinned model, effort and mode stay the same and the model stays offered;
                # any other change is a selection change and aborts the turn.
                try:
                    update = {"configOptions": u.get("configOptions")}
                    same = selected(update) == selected(self.config)
                    same = same and selected(update)[1] in option(update, "model")[1]
                except Failure:
                    same = False
                if not same:
                    raise RejectedAction("OpenWing: selection changed during prompt")
                self.config = {**self.config, "configOptions": update["configOptions"]}
            elif kind not in (
                "usage_update",
                "agent_thought_chunk",
                "session_info_update",
                "available_commands_update",
                "config_option_update",
            ):
                raise Failure("OpenWing: unexpected ACP action")

    def _call(self, method, until, **params):
        (result,) = self._rpc(method, until, **params)
        return result

    def _set(self, key, value, until):
        self.config = self._call("session/set_config_option", until, configId=key, value=value)
        if option(self.config, key)[0] != value:
            raise Failure("OpenWing: ACP selection mismatch")

    def select(self, model, effort, until):
        if model not in self.models:
            raise Failure("OpenWing: unavailable or unapproved model")
        self._set("model", model, until)
        desired = catalog.effort(effort, option(self.config, "effort")[1])
        if desired:
            self._set("effort", desired, until)
        selected, choices = option(self.config, "model")
        if option(self.config, "mode")[0] != "build" or selected != model or model not in choices:
            raise Failure("OpenWing: Build model mismatch")
        return [v for v in option(self.config, "effort")[1] if v in catalog.LEVELS]

    def ask(self, text, model, effort, until):
        self.select(model, effort, until)
        if self.wire.channel:
            ch = self.wire.channel
            ready_by = min(until, time.monotonic() + 3)
            while not ch.ready():
                if time.monotonic() >= ready_by or self.wire.proc.poll() is not None:
                    raise Failure("OpenWing: MCP catalog unavailable")
                time.sleep(0.01)
            self.batch = Batch(ch, self.sid)
        for item in self._rpc("session/prompt", until, prompt=[dict(type="text", text=text)]):
            if isinstance(item, str):
                yield item
            else:
                if item.get("stopReason") != "end_turn":
                    raise RejectedAction("OpenWing: incomplete turn")
                if item.get("usage") is not None and not isinstance(item["usage"], dict):
                    raise Failure("OpenWing: invalid usage")
                if self.batch:
                    yield from self.batch.finish()
                    self.batch = None
                yield item.get("usage") or {}
