"""Join OpenCode ACP events with the MCP acknowledgement for this turn."""

from dataclasses import dataclass

from .wire import Failure, encode


class RejectedAction(Failure):
    """Do not invite a second attempt at a blocked or ambiguous tool batch."""


@dataclass(frozen=True)
class Proposal:
    name: str
    args: dict


@dataclass
class Call:
    wire: str
    args: dict | None = None
    complete: bool = False


def receipt(event):
    content = event.get("content")
    output = event.get("rawOutput", {})
    if (
        not isinstance(output, dict)
        or output.get("error")
        or not isinstance(output.get("metadata", {}), dict)
        or output.get("metadata", {}).get("truncated")
    ):
        raise RejectedAction("OpenWing: invalid proposal output")
    if (
        not isinstance(content, list)
        or len(content) != 1
        or not isinstance(content[0], dict)
        or content[0].get("type") != "content"
    ):
        raise RejectedAction("OpenWing: missing receipt")
    part = content[0].get("content")
    if not isinstance(part, dict) or part.get("type") != "text":
        raise RejectedAction("OpenWing: invalid receipt")
    return part.get("text")


class Batch:
    def __init__(self, channel, sid):
        self.turn = channel.turn(sid)
        self.names = channel.names
        self.calls = {}
        self.seen = set()
        self.size = 0

    def event(self, u):
        ident = u.get("toolCallId")
        name = u.get("name")
        status = u.get("status")
        if (
            not isinstance(ident, str)
            or not ident
            or len(ident) > 512
            or ":" in ident
            or "opencode/child-session" in (u.get("_meta") or {})
        ):
            raise RejectedAction("OpenWing: invalid or nested tool call")
        if u.get("sessionUpdate") == "tool_call":
            if (
                status != "pending"
                or ident in self.calls
                or len(self.calls) >= 12
                or not isinstance(name, str)
                or name not in self.names
                or u.get("rawInput") not in (None, {})
            ):
                raise RejectedAction("OpenWing: unexpected or duplicate pending action")
            self.calls[ident] = Call(name)
            return
        call = self.calls.get(ident)
        if (
            not call
            or call.complete
            or name not in (None, call.wire)
            or u.get("sessionUpdate") != "tool_call_update"
        ):
            raise RejectedAction("OpenWing: unpaired action update")
        if status == "in_progress":
            args = u.get("rawInput")
            if not isinstance(args, dict):
                raise RejectedAction("OpenWing: invalid action arguments")
            if call.args is None:
                self.size += len(encode(args).encode())
                if self.size > 1_000_000:
                    raise RejectedAction("OpenWing: action batch too large")
                call.args = args
            elif encode(args) != encode(call.args):
                raise RejectedAction("OpenWing: action arguments changed")
            return
        if status != "completed" or call.args is None or "rawInput" in u:
            raise RejectedAction("OpenWing: proposal not confirmed")
        text = receipt(u)
        signature = encode([call.wire, call.args])
        if signature in self.seen or not self.turn.check(call.wire, call.args, text):
            raise RejectedAction("OpenWing: forged or repeated proposal")
        self.seen.add(signature)
        call.complete = True

    def finish(self):
        if not self.turn.seal() or not all(c.complete for c in self.calls.values()):
            raise RejectedAction("OpenWing: incomplete proposal batch")
        return [Proposal(self.names[c.wire], c.args) for c in self.calls.values()]
