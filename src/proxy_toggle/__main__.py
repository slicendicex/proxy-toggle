"""Launch the ProxyToggle notification area application."""

import argparse
import sys

from proxy_toggle.core.proxy import ProxyError, ProxyManager
from proxy_toggle.windows.tray import TrayWindow
from proxy_toggle.windows.wininet import WinInetProxyAdapter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ProxyToggle")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--gui", action="store_true", help="Run the Windows proxy GUI.")
    modes.add_argument("--startup", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument(
        "--preview-gui", action="store_true", help="Run with sample data."
    )
    options = parser.parse_args(argv)
    gui = (
        options.gui
        or options.preview_gui
        or options.startup
        or getattr(sys, "frozen", False)
    )
    try:
        if gui:
            from proxy_toggle.ui.application import run_gui

            started = run_gui(preview=options.preview_gui)
        else:
            manager = ProxyManager(WinInetProxyAdapter())
            started = TrayWindow(manager).run()
    except ModuleNotFoundError as error:
        if options.startup and error.name in ("customtkinter", "PIL"):
            return 1
        if not gui or error.name not in (
            "customtkinter",
            "PIL",
        ):
            raise
        print('Install the GUI extra with pip install -e ".[gui]".', file=sys.stderr)
        return 1
    except OSError, ProxyError, RuntimeError:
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
