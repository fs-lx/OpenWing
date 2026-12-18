"""Install a private runtime copy without rewriting Hermes configuration."""

import os
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def install():
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes").expanduser().resolve()
    plugins = home / "plugins"
    plugins.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = plugins / "openwing"
    if os.path.lexists(dest) or os.path.lexists(plugins / "model-providers" / "openwing"):
        raise SystemExit(
            "OpenWing already exists; preserve the installed copy before replacing it."
        )
    with tempfile.TemporaryDirectory(dir=plugins, prefix=".stage-openwing-") as tmp:
        copy = Path(tmp) / "openwing"
        copy.mkdir(mode=0o700)
        (copy / "wing").mkdir(mode=0o700)
        for src in [ROOT / "__init__.py", ROOT / "plugin.yaml", *(ROOT / "wing").glob("*.py")]:
            if src.is_symlink() or not src.is_file():
                raise SystemExit("Invalid OpenWing source layout")
            shutil.copyfile(src, copy / src.relative_to(ROOT))
        copy.rename(dest)
    print(dest)


if __name__ == "__main__":
    install()
