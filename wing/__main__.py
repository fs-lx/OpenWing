"""No-prompt diagnostic. Uses only the Python standard library."""

import argparse
import json
import os
import time

from .acp import Peer
from .wire import Failure


def main():
    parser = argparse.ArgumentParser(
        description="Check the OpenCode ACP catalog without sending a prompt."
    )
    parser.add_argument(
        "--check-all",
        action="store_true",
        help="Select each reviewed model, then read its live effort options",
    )
    args = parser.parse_args()
    start = time.monotonic()
    try:
        with Peer([os.environ.get("OPENWING_COMMAND") or "opencode", "acp"], start + 30) as peer:
            models = {
                name: peer.select(name, None, start + 30) if args.check_all else None
                for name in peer.models
            }
            if not models:
                raise Failure("OpenWing: no reviewed models available")
    except (OSError, Failure, ValueError) as error:
        parser.exit(
            1,
            (
                str(error)
                if isinstance(error, Failure)
                else "Cannot negotiate OpenCode ACP. Check opencode --version and OPENWING_COMMAND."
            )
            + "\n",
        )
    print(
        json.dumps(
            dict(
                provider="openwing",
                mode="build",
                models=models,
                seconds=round(time.monotonic() - start, 3),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
