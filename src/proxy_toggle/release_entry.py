"""Entry point for the portable Windows executable."""

import argparse
import sys

from proxy_toggle.ui.application import run_gui


def main() -> int:
    parser = argparse.ArgumentParser(prog="ProxyToggle")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--gui", action="store_true", help="Run the Windows proxy GUI.")
    modes.add_argument("--startup", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    try:
        started = run_gui()
    except OSError, RuntimeError:
        if not options.startup:
            print("ProxyToggle could not start or continue running.", file=sys.stderr)
        return 1
    if not started and not options.startup:
        print(
            "ProxyToggle is already running in this Windows session.", file=sys.stderr
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
