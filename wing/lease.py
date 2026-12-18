"""A client owns at most one idle peer. No shared or external history cache."""

import hashlib
import threading
import time
from contextlib import AbstractContextManager
from dataclasses import dataclass
from weakref import proxy

from .acp import Peer
from .wire import Failure, encode


def fingerprint(data):
    return hashlib.sha256(encode(data).encode()).digest()


@dataclass
class State:
    peer: Peer
    key: bytes
    prefix: bytes
    length: int
    expected: list
    turns: int
    expires: float
    timer: threading.Timer | None = None

    def accepts(self, key, history):
        suffix = history[self.length :]
        if not (
            suffix
            and key
            and self.key == key
            and time.monotonic() < self.expires
            and self.peer.wire.proc.poll() is None
        ):
            return False
        if fingerprint(history[: self.length]) != self.prefix:
            return False
        if self.expected:
            return (
                all(m["role"] == "tool" for m in suffix)
                and [m.get("tool_call_id") for m in suffix] == self.expected
            )
        return len(suffix) == 1 and suffix[0]["role"] == "user"

    def discard(self):
        if self.timer:
            self.timer.cancel()
        self.peer.close()


class Slot:
    def __init__(self, idle):
        self.idle = idle
        self.lock = threading.Lock()
        self.closed = False
        self.state = None
        self.active = {}

    def start(self, stream, key, history):
        with self.lock:
            if self.closed:
                raise Failure("OpenWing: client closed")
            self.active[stream.token] = stream
            old, self.state = self.state, None
        if old:
            if old.timer is not None:
                old.timer.cancel()
            if old.accepts(key, history):
                return old
            old.discard()
        return None

    def park(self, stream, peer, key, history, row, turns):
        if not key or self.idle <= 0 or turns >= 8:
            return False
        calls = [c["id"] for c in row.get("tool_calls", [])]
        state = State(
            peer,
            key,
            fingerprint([*history, row]),
            len(history) + 1,
            calls,
            turns,
            time.monotonic() + self.idle,
        )
        timer = state.timer = threading.Timer(self.idle, self.expire, args=(state,))
        timer.daemon = True
        with self.lock:
            if self.closed or stream.cancelled.is_set() or self.state:
                return False
            self.state = state
            stream.peer = None
            timer.start()
        return True

    def expire(self, state):
        with self.lock:
            if self.state is not state:
                return
            self.state = None
        state.discard()

    def close(self):
        with self.lock:
            self.closed = True
            old, self.state = self.state, None
            active = list(self.active.values())
        if old:
            old.discard()
        for stream in active:
            stream.close()


class Stream(AbstractContextManager):
    """Cross-thread close signals the pipe, but its reader owns file descriptor teardown."""

    def __init__(self, generate, *args):
        self.peer = None
        self.cancelled = threading.Event()
        self.reading = threading.Lock()
        # Weak proxies break both generator and active-stream reference cycles.
        # Dropping the last iterator can now close the peer immediately.
        self.token = object()
        self.iterator = generate(proxy(self), *args)

    def __del__(self):
        self.close()

    def __iter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def __next__(self):
        with self.reading:
            if self.cancelled.is_set():
                self.iterator.close()
                raise StopIteration
            item = next(self.iterator)
            if self.cancelled.is_set():
                self.iterator.close()
                raise StopIteration
            return item

    def close(self):
        self.cancelled.set()
        p = self.peer
        if p:
            p.wire.cancel()
        if self.reading.acquire(False):
            try:
                self.iterator.close()
            finally:
                self.reading.release()
