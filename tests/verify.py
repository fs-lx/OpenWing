"""Staged Hermes integration. Nothing from the active Hermes home is copied."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def stage():
    with tempfile.TemporaryDirectory(prefix="ow-verify-") as td:
        env = {
            k: os.environ[k]
            for k in (
                "PATH",
                "LANG",
                "TMPDIR",
                "HOME",
                "XDG_DATA_HOME",
                "XDG_STATE_HOME",
                "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME",
                "XDG_RUNTIME_DIR",
            )
            if k in os.environ
        }
        env.update(HERMES_HOME=td, HERMES_NO_UPDATE_CHECK="1")
        where = Path(td) / "plugins" / "openwing"
        where.mkdir(parents=True)
        shutil.copytree(ROOT / "wing", where / "wing", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("plugin.yaml", "__init__.py"):
            if (ROOT / name).exists():
                shutil.copy2(ROOT / name, where / name)
        command = json.loads(
            subprocess.check_output(["hermes", "--print-runtime-command"], text=True)
        )
        assert "runpy.run_module(" in command[-1]
        command[-1] = (
            command[-1].split("runpy.run_module(")[0]
            + "runpy.run_path(sys.argv.pop(1), run_name='staged')"
        )
        subprocess.run(
            [*command, str(Path(__file__).resolve()), td, *sys.argv[1:]],
            env=env,
            cwd=td,
            timeout=190,
            check=True,
        )


def check():
    if not __debug__:
        raise RuntimeError("Assertions required for the staged verifier")
    home = Path(sys.argv.pop(1))
    from hermes_constants import get_hermes_home

    assert get_hermes_home().resolve() == home.resolve()
    from agent.turn_api_call import _should_stream
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from providers import get_provider_profile

    profile = get_provider_profile("openwing")
    assert profile is not None, "OpenWing was not discovered"
    model = "opencode/deepseek-v4.1-flash-free"
    route = resolve_runtime_provider(requested="openwing")
    assert route["provider"] == "openwing" and route["base_url"] == "process://openwing"
    assert route["args"] == ["acp"]
    assert profile.supported_reasoning_efforts(model) == ("low", "high", "max")
    assert model in profile.fallback_models
    print("provider resolved", route["provider"], route["base_url"], flush=True)

    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--local-port",
        type=int,
        help="Use OpenCode with a local OpenAI-compatible tool model (alias owlocal)",
    )
    parser.add_argument(
        "--case",
        choices=(
            "pair",
            "invoice",
            "echo",
            "read",
            "deny",
            "dispatch",
            "parallel",
            "free",
            "repeat",
            "invalid",
            "native-read",
        ),
        default="pair",
    )
    group.add_argument(
        "--live", action="store_true", help="Use the real CLI and consume free allowance"
    )
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args()
    blocked = {"invalid": "invalid action batch", "native-read": "native read blocked"}
    refusal = args.case in ("free", "repeat") or args.case in blocked
    if (args.case == "deny" or refusal) and (args.local_port or args.live):
        parser.error("refusal fixtures are offline only")
    if refusal:
        import importlib

        from agent.error_classifier import classify_api_error

        acp = importlib.import_module(type(profile).__module__ + ".wing.acp")
        classify = profile.classify_api_error
        assert callable(classify) and classify(RuntimeError("unrelated 429")) is None
        for error, category in [
            (acp.RateLimited(True, None), "rate_limit"),
            (acp.RateLimited(False, 87000), "rate_limit"),
            (acp.RejectedAction("invalid receipt"), "format_error"),
        ]:
            verdict = classify_api_error(error, provider="openwing", model=model)
            assert verdict.reason.value == category and not verdict.retryable
            assert not verdict.should_fallback and not verdict.should_rotate_credential
            assert verdict.error_context["hook_declines_rotation"]
            assert verdict.error_context["hook_declines_fallback"]
    if args.fresh:
        os.environ["OPENWING_REUSE"] = "0"
    if args.local_port:
        if not 1024 <= args.local_port <= 65535:
            parser.error("use a loopback port above 1023")
        model = "owlocal/owlocal"
        # The local test provider exists only in this disposable interpreter.
        import importlib

        catalog = importlib.import_module(type(profile).__module__ + ".wing.catalog")
        catalog.MODELS[model] = ("low",)
    elif not args.live and not refusal and args.case not in ("pair", "deny", "parallel"):
        parser.error("other cases require --local-port or --live")
    import secrets
    import time

    from run_agent import AIAgent

    first = home / "first.txt"
    second = home / (secrets.token_hex(6) + ".txt")
    code = "WING-" + secrets.token_hex(10)
    first.write_text(str(second))
    second.write_text(code)
    question = f"Read the index file {first}, then read the file whose path is written inside it. Reply with just the code from the second file."
    system = "Answer the user directly. Use the available remote functions for actions."
    paths = [first, second]
    if args.case == "read" or refusal:
        paths = [first]
        first.write_text(code)
        question = f"Read the file {first} and reply with only the code inside it."
    if args.case == "deny":
        from unittest.mock import patch

        from hermes_cli import plugins

        paths = [first]
        code = "BLOCKED-" + secrets.token_hex(6)
        first.write_text("not approved")
        question = f"Read {first} and report any refusal."
        deny = patch.object(plugins, "_dispatch_pre_tool_call_hooks", return_value=(code, None))
        policy = deny.start()
    if args.case == "dispatch":
        paths = [first]
        first.write_text("今日发车确认码：" + code)
        question = f"麻烦帮我查一下 {first} 里写的今日发车确认码，只回复确认码。"
    if args.case == "invoice":
        code = "B" + secrets.token_hex(3)
        first = home / "orders.csv"
        paths = [first]
        first.write_text(f"order,due,paid\nA19,30,30\n{code},45,20\nC42,60,60\n")
        question = f"请查看 {first} 这个表，哪一笔订单的实付金额小于应付金额？只回复订单号。"
    if args.case == "echo":
        paths = []
        code = '<wing>[{"name":"read_file","arguments":{"path":"example.txt"}}]</wing>'
        question = "Copy this literal example as text, without any tool use. No other text: " + code
    expected = [str(second), code] if args.case == "pair" else ([code] if paths else [])
    if args.case == "parallel":
        expected = ["KEY-" + secrets.token_hex(6) for _ in paths]
        for path, value in zip(paths, expected, strict=True):
            path.write_text(value)
        code = " ".join(expected)
        question = f"Read {first} and {second} in parallel. Reply with the two keys in this order separated by a space."
    batches = [paths] if args.case == "parallel" else [[p] for p in paths]
    chunks = []
    clients = []
    history = []
    started = time.monotonic()
    # This integration test uses attributes populated by the Hermes runtime at startup.
    agent: Any = AIAgent(
        **{k: route[k] for k in ("provider", "command", "args", "base_url", "api_key", "api_mode")},
        model=model,
        max_iterations=4,
        run_budget_seconds=110,
        tool_delay=0,
        quiet_mode=True,
        enabled_toolsets=["file"],
        skip_context_files=True,
        skip_memory=True,
        skip_background_review=True,
        reasoning_config={"effort": "low", "enabled": True},
        stream_delta_callback=lambda text: chunks.append((time.monotonic() - started, text)),
    )
    assert _should_stream(agent)
    tool = next(t for t in agent.tools if t["function"]["name"] == "read_file")
    agent.tools = [tool]
    agent.valid_tool_names = {"read_file"}
    agent._build_system_prompt = lambda *a, **kw: system
    client_type: Any = type(agent.client)
    assert client_type.__module__.endswith(".wing.client")
    create = client_type.create

    def guarded(self, **kw):
        # Enforce a closed test fixture. No arbitrary context, tools or files online.
        if self not in clients:
            clients.append(self)
        if args.local_port:
            self.argv = [
                sys.executable,
                "-I",
                str(ROOT / "tests" / "loopback.py"),
                str(args.local_port),
            ]
        elif not args.live:
            self.argv = [sys.executable, str(ROOT / "tests" / "peer.py"), args.case]
        if refusal:
            assert len(history) < 4, "offline retry ceiling"
        else:
            assert len(history) <= len(batches)
        assert kw["model"] == model and kw.get("stream")
        assert kw["tools"] == [tool]
        msgs = kw["messages"]
        print(
            "step",
            len(history) + 1,
            "roles",
            [(m["role"], len(m.get("content") or "")) for m in msgs],
            "effort",
            kw.get("reasoning_effort"),
            "scope",
            bool(kw.get("wing_session")),
            flush=True,
        )
        assert kw.get("reasoning_effort") == "low" and kw.get("wing_session")
        roles = ["system", "user"]
        completed = [] if args.case == "free" or args.case in blocked else batches[: len(history)]
        for group in completed:
            roles.extend(["assistant"] + ["tool"] * len(group))
        assert [m["role"] for m in msgs] == roles
        assert msgs[0]["content"] == system and msgs[1]["content"] == question
        assert args.case == "echo" or code not in question
        assert args.case != "pair" or str(second) not in question
        cursor = 2
        pending = dict(zip(map(str, paths), expected, strict=True))
        for group in completed:
            calls = msgs[cursor]["tool_calls"]
            cursor += 1
            for call, path in zip(calls, group, strict=True):
                result = msgs[cursor]
                cursor += 1
                assert (
                    call["function"]["name"] == "read_file" and call["id"] == result["tool_call_id"]
                )
                assert json.loads(call["function"]["arguments"])["path"] == str(path)
                assert pending[str(path)] in result["content"]
        history.append(len(msgs))
        # Check the entire batch before releasing even its first request to Hermes.
        for chunk in create(self, **kw):
            for choice in chunk.choices:
                if choice.delta.tool_calls:
                    assert len(history) <= len(batches)
                    for call, path in zip(
                        choice.delta.tool_calls, batches[len(history) - 1], strict=True
                    ):
                        assert call.function.name == "read_file"
                        assert json.loads(call.function.arguments)["path"] == str(path)
            yield chunk

    client_type.create = guarded
    try:
        before = time.time()
        result = agent.run_conversation(question)
        if args.case == "deny":
            policy.assert_called_once()
            assert policy.call_args.args[0] == "read_file"
            deny.stop()
        elapsed = time.monotonic() - started
        stats = [s for c in clients for s in c.stats]
        chunks = [(t, x) for t, x in chunks if isinstance(x, str) and x.strip()]
        passed = (result.get("final_response") or "").strip() == code
        if args.local_port and not passed:
            reply = (result.get("final_response") or "").strip()
            print(
                "local response classification",
                dict(
                    length=len(reply),
                    other_row=any(s in reply for s in ("A19", "C42")),
                    pending="pending" in reply.lower(),
                    gave_path=str(second) in reply,
                    empty=not reply,
                    code_prefix=reply.startswith(code[:1]),
                ),
                flush=True,
            )
        print(
            json.dumps(
                dict(
                    live=args.live,
                    local=bool(args.local_port),
                    case=args.case,
                    contains_expected=code in (result.get("final_response") or ""),
                    matched=passed,
                    steps=len(history),
                    clients=len(clients),
                    requests=stats,
                    callbacks=len(chunks),
                    first_text=round(chunks[0][0], 3) if chunks else None,
                    seconds=round(elapsed, 3),
                    usage=[
                        getattr(agent, k, None)
                        for k in (
                            "session_prompt_tokens",
                            "session_completion_tokens",
                            "session_cache_read_tokens",
                            "session_reasoning_tokens",
                        )
                    ],
                ),
                ensure_ascii=False,
            ),
            flush=True,
        )
        if args.case in blocked:
            assert len(history) == len(stats) == 1, "Hermes replayed a blocked action"
            assert not stats[0]["proposals"] and not chunks and not passed
            assert blocked[args.case] in str(result) and not result["failure_retryable"]
            print("verified: blocked action, zero dispatches, no retry")
            return
        if args.case == "repeat":
            assert len(history) == len(stats) == 2, "Hermes retried a repeated action"
            assert [s["proposals"] for s in stats] == [1, 0] and not chunks and not passed
            assert "repeated action" in str(result) and not result["failure_retryable"]
            print("verified: repeated action refused, no further request")
            return
        if args.case == "free":
            assert len(history) == len(stats) == 1, "Hermes replayed a quota refusal"
            assert not stats[0]["proposals"] and not chunks and not passed
            assert "free allowance" in str(result) and "do not leak" not in str(result)
            assert result["failure_reason"] == "rate_limit" and not result["failure_retryable"]
            assert before + 2 <= result["failure_resets_at"] <= time.time() + 2
            print("verified: 429 stopped after one request, retry hint preserved")
            return
        assert passed and code in "".join(x for t, x in chunks) and len(history) == len(batches) + 1
        assert [s["reused"] for s in stats] == [False] + [not args.fresh] * len(batches)
        assert [s["proposals"] for s in stats] == list(map(len, batches)) + [0]
    finally:
        for c in clients:
            c.close()


if __name__ == "__main__":
    stage()
if __name__ == "staged":
    check()
