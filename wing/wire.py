"""Bounded JSON-RPC lines. One reader/writer; cancellation signals the child only."""

import json
import os
import selectors
import subprocess
import tempfile
import time
from pathlib import Path

from .bridge import Channel, closed_policy
from .catalog import DEFAULT

LIMIT = 4 << 20


class Failure(RuntimeError):
    """Safe to display. Never interpolate upstream text, arguments or stderr."""


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("OpenWing: duplicate key")
    return obj


def invalid(value):
    raise ValueError("OpenWing: invalid number")


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


class Wire:
    def __init__(self, argv, tools=None):
        self._tmp = tempfile.TemporaryDirectory(prefix="openwing-")
        self.cwd = Path(self._tmp.name).resolve() / "workspace"
        try:
            self.cwd.mkdir(mode=0o700)
            # OpenCode v2 discovers AGENTS.md up the tree. Give it a project
            # boundary even when TMPDIR is inside a real project or home.
            (self.cwd / ".git").mkdir(mode=0o700)
            self.channel = Channel(self.cwd.parent, tools) if tools else None
            rules = self.channel.config() if self.channel else closed_policy()
            # The temporary ACP session is not the user's conversation. Hermes
            # owns its title; a second model request here only spends allowance.
            agents = {**rules.pop("agents", {}), "title": {"disabled": True}}
            config = dict(model=DEFAULT, compaction={"auto": False}, agents=agents, **rules)
            (self.cwd / "opencode.json").write_text(encode(config), encoding="utf-8")
            env = {
                k: os.environ[k]
                for k in (
                    "HOME",
                    "PATH",
                    "LANG",
                    "TMPDIR",
                    "XDG_DATA_HOME",
                    "XDG_STATE_HOME",
                    "XDG_RUNTIME_DIR",
                    "XDG_CACHE_HOME",
                    "XDG_CONFIG_HOME",
                )
                if k in os.environ
            }
            env.update(
                HOME=str(self.cwd.parent),
                XDG_CONFIG_HOME=str(self.cwd.parent / ".config"),
                XDG_CACHE_HOME=str(self.cwd.parent / ".cache"),
                XDG_DATA_HOME=env.get("XDG_DATA_HOME") or str(Path.home() / ".local/share"),
                XDG_STATE_HOME=env.get("XDG_STATE_HOME") or str(Path.home() / ".local/state"),
            )
            self.proc = subprocess.Popen(
                argv,
                cwd=self.cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                start_new_session=True,
            )
        except BaseException:
            self._tmp.cleanup()
            raise
        assert self.proc.stdout and self.proc.stdin
        self.reader, self.writer = self.proc.stdout, self.proc.stdin
        self.buf = bytearray()
        self.seq = 0
        try:
            for stream in (self.reader, self.writer):
                os.set_blocking(stream.fileno(), False)
        except BaseException:
            self.close()
            raise

    def cancel(self):
        if self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        self.cancel()
        self.proc.wait(timeout=3)
        self.reader.close()
        self.writer.close()
        self._tmp.cleanup()

    @staticmethod
    def wait(stream, event, until):
        left = until - time.monotonic()
        with selectors.DefaultSelector() as poll:
            poll.register(stream, event)
            if left <= 0 or not poll.select(left):
                raise TimeoutError("OpenWing: ACP deadline")

    def send(self, obj, until):
        packet = memoryview((encode({"jsonrpc": "2.0", **obj}) + "\n").encode())
        if len(packet) > LIMIT:
            raise Failure("OpenWing: request too large")
        stream = self.writer
        while packet:
            self.wait(stream, selectors.EVENT_WRITE, until)
            packet = packet[os.write(stream.fileno(), packet) :]

    def read(self, until):
        stream = self.reader
        while True:
            if time.monotonic() >= until:
                raise TimeoutError("OpenWing: ACP deadline")
            end = self.buf.find(b"\n")
            if end > LIMIT or (end < 0 and len(self.buf) > LIMIT):
                raise Failure("OpenWing: oversized frame")
            if end >= 0:
                raw = self.buf[:end]
                del self.buf[: end + 1]
                try:
                    obj = decode(raw.decode())
                except (ValueError, RecursionError):
                    raise Failure("OpenWing: invalid frame") from None
                if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
                    raise Failure("OpenWing: bad RPC")
                return obj
            self.wait(stream, selectors.EVENT_READ, until)
            data = os.read(stream.fileno(), 65536)
            if not data:
                raise Failure("OpenWing: ACP stream ended early")
            self.buf.extend(data)
