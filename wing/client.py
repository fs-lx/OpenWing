"""Hermes' synchronous Chat Completions client seam. No HTTP transport."""

import math
import os
import time
import uuid
from collections import deque
from contextlib import AbstractContextManager
from types import SimpleNamespace
from typing import Any

from openai.types.chat import ChatCompletion, ChatCompletionChunk

from .acp import Peer, Pending
from .catalog import MODELS
from .dialogue import Request
from .lease import Slot, Stream, fingerprint
from .wire import Failure


def meter(report):
    if not report:
        return None

    def value(key):
        n = report.get(key, 0)
        if type(n) is not int or n < 0:
            raise Failure("OpenWing: invalid usage")
        return n

    read = value("cachedReadTokens")
    write = value("cachedWriteTokens")
    thought = value("thoughtTokens")
    prompt = value("inputTokens") + read + write
    output = value("outputTokens") + thought
    return dict(
        prompt_tokens=prompt,
        completion_tokens=output,
        total_tokens=prompt + output,
        prompt_tokens_details=dict(cached_tokens=read, cache_write_tokens=write),
        completion_tokens_details=dict(reasoning_tokens=thought),
    )


def deadline(timeout):
    seconds = getattr(timeout, "read", timeout)
    if seconds is None:
        seconds = 150
    if not isinstance(seconds, (float, int)) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("OpenWing: invalid timeout")
    return time.monotonic() + min(seconds, 600)


class Client(AbstractContextManager):
    base_url = "process://openwing"
    api_key = "openwing"

    def __init__(self, argv=None, timeout=None, idle=30):
        self.slot = Slot(idle if os.getenv("OPENWING_REUSE") != "0" else 0)
        self.stats = deque(maxlen=32)
        self.argv = argv or [os.environ.get("OPENWING_COMMAND") or "opencode", "acp"]
        self.timeout = timeout
        self.chat = SimpleNamespace(completions=self)

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.slot.close()

    @property
    def warm(self):
        return bool(self.slot.state)

    def create(
        self,
        *,
        model,
        messages,
        tools=None,
        tool_choice=None,
        parallel_tool_calls=True,
        stream=False,
        timeout=None,
        reasoning_effort=None,
        wing_session=None,
        **options,
    ):
        if model not in MODELS:
            raise Failure("OpenWing: unapproved model")
        req = Request(messages, tools, tool_choice, parallel_tool_calls)
        until = deadline(self.timeout if timeout is None else timeout)
        output = Stream(self._generate, req, model, reasoning_effort, wing_session, until, stream)
        if stream:
            return output
        (result,) = output
        return result

    def _generate(self, owner, req, model, effort, scope, until, stream):
        meta: dict[str, Any] = dict(
            id="chatcmpl-" + uuid.uuid4().hex, created=int(time.time()), model=model
        )
        key = (
            fingerprint([scope, model, effort, req.tools, req.choice, req.parallel])
            if scope
            else None
        )
        p = None
        try:
            prior = self.slot.start(owner, key, req.history)
            for attempt in range(2):
                p = owner.peer = prior.peer if prior else Peer(self.argv, until, owner)
                if owner.cancelled.is_set():
                    raise Failure("OpenWing: interrupted")
                answer = req.answer()
                usage = None
                text = req.prompt(prior.length if prior else 0)
                if attempt:
                    text = (
                        "Correction: do not attempt a native call. Write the remote request as ordinary text only. "
                        + text
                    )
                self.stats.append(
                    dict(bytes=len(text.encode()), reused=bool(prior), correction=bool(attempt))
                )
                try:
                    for part in p.ask(text, model, effort, until):
                        if owner.cancelled.is_set():
                            raise Failure("OpenWing: interrupted")
                        if isinstance(part, dict):
                            usage = meter(part)
                            continue
                        chunk = answer.feed(part)
                        if stream and chunk:
                            yield ChatCompletionChunk(
                                **meta,
                                object="chat.completion.chunk",
                                choices=[
                                    dict(index=0, delta=dict(content=chunk), finish_reason=None)
                                ],
                            )
                    break
                except Pending:
                    if attempt or answer.size or not req.tools or owner.cancelled.is_set():
                        raise
                    p.close()
                    owner.peer = p = prior = None
            row = answer.finish()
            calls = row.get("tool_calls", [])
            reason = "tool_calls" if calls else "stop"
            if stream:
                delta: dict[str, Any] = (
                    {"tool_calls": [dict(index=i, **c) for i, c in enumerate(calls)]}
                    if calls
                    else {}
                )
                if rest := row["content"][answer.sent :]:
                    delta["content"] = rest
                yield ChatCompletionChunk(
                    **meta,
                    object="chat.completion.chunk",
                    usage=usage,
                    choices=[dict(index=0, delta=delta, finish_reason=reason)],
                )
            else:
                yield ChatCompletion(
                    **meta,
                    object="chat.completion",
                    usage=usage,
                    choices=[dict(index=0, message=row, finish_reason=reason)],
                )
            if time.monotonic() < until and self.slot.park(
                owner, p, key, req.history, row, prior.turns + 1 if prior else 1
            ):
                p = None
        finally:
            owner.peer = None
            if p:
                p.close()
            with self.slot.lock:
                self.slot.active.pop(owner.token, None)
