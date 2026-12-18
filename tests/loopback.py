"""Use only an explicitly local provider on ephemeral test data."""

import json
import os
import shutil
import sys
from pathlib import Path

port = int(sys.argv[1])
if not 1024 <= port <= 65535:
    raise ValueError("Expected a loopback test port")
p = Path.cwd() / "opencode.json"
assert p.parent.name == "workspace" and p.parent.parent.name.startswith("openwing-")
c = json.loads(p.read_text())
c["model"] = "owlocal/owlocal"
c["providers"] = {
    "owlocal": {
        "name": "Test on loopback",
        "package": "@opencode/ai/providers/openai-compatible",
        "env": ["LOCAL_CLIENT"],
        "settings": {"baseURL": f"http://127.0.0.1:{port}/v1"},
        "models": {
            "owlocal": {"name": "Loopback only", "body": {"temperature": 0, "max_tokens": 128}}
        },
    }
}
c["policies"] += [
    dict(action="provider.use", resource="*", effect="deny"),
    dict(action="provider.use", resource="owlocal", effect="allow"),
]
p.write_text(json.dumps(c))
env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "TMPDIR", "LANG")}
env["LOCAL_CLIENT"] = "local-only"
cli = shutil.which("opencode")
if cli is None:
    raise SystemExit("OpenCode is required")
os.execve(cli, ["opencode", "acp"], env)
