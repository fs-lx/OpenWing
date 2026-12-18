"""Staged Hermes integration. Nothing from the active Hermes home is copied."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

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
    parser.add_argument(
        "--live", action="store_true", help="Use the real CLI and consume free allowance"
    )
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args()
    if args.fresh:
        os.environ["OPENWING_REUSE"] = "0"
    import secrets
    import time

    from run_agent import AIAgent

    first = home / "first.txt"
    second = home / (secrets.token_hex(6) + ".txt")
    code = "WING-" + secrets.token_hex(10)
    first.write_text(str(second))
    second.write_text(code)
    question = f"Use the remote Hermes read_file function twice. First read {first} then read the path found inside it. Reply with only the exact code from that second file. Do not use local tools."
    system = "You are a remote text assistant. Use the provided Hermes function protocol. Never use built-in OpenCode tools."
    chunks = []
    clients = []
    history = []
    started = time.monotonic()
    agent = AIAgent(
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
    client_type = type(agent.client)
    assert client_type.__module__.endswith(".wing.client")
    create = client_type.create

    def guarded(self, **kw):
        # Enforce a closed test fixture. No arbitrary context, tools or files online.
        if self not in clients:
            clients.append(self)
        if not args.live:
            self.argv = [sys.executable, str(ROOT / "tests" / "peer.py"), "pair"]
        assert len(history) < 3 and kw["model"] == model and kw.get("stream")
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
        assert [m["role"] for m in msgs] == ["system", "user"] + ["assistant", "tool"] * len(
            history
        )
        assert msgs[0]["content"] == system and msgs[1]["content"] == question
        assert code not in question and str(second) not in question
        for i, (request, result) in enumerate(zip(msgs[2::2], msgs[3::2], strict=True)):
            (call,) = request["tool_calls"]
            assert call["function"]["name"] == "read_file" and call["id"] == result["tool_call_id"]
            assert json.loads(call["function"]["arguments"])["path"] == str([first, second][i])
            assert [str(second), code][i] in result["content"]
        history.append(len(msgs))
        # Constrain each allowed read to exactly one synthetic file, even for a bad model response.
        for chunk in create(self, **kw):
            for choice in chunk.choices:
                if choice.delta.tool_calls:
                    (call,) = choice.delta.tool_calls
                    assert call.function.name == "read_file"
                    assert json.loads(call.function.arguments)["path"] == str(
                        [first, second][len(history) - 1]
                    )
            yield chunk

    client_type.create = guarded
    try:
        result = agent.run_conversation(question)
        elapsed = time.monotonic() - started
        stats = [s for c in clients for s in c.stats]
        chunks = [(t, x) for t, x in chunks if isinstance(x, str) and x.strip()]
        passed = result.get("final_response", "").strip() == code
        print(
            json.dumps(
                dict(
                    live=args.live,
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
        assert passed and code in "".join(x for t, x in chunks) and len(history) == 3
        assert [s["reused"] for s in stats if not s["correction"]] == [
            False,
            not args.fresh,
            not args.fresh,
        ]
    finally:
        for c in clients:
            c.close()


if __name__ == "__main__":
    stage()
if __name__ == "staged":
    check()
