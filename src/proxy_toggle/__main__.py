"""Launch the ProxyToggle notification area application."""

import sys

from proxy_toggle.core.proxy import ProxyError, ProxyManager
from proxy_toggle.diagnostics.engine import DiagnosticsEngine
from proxy_toggle.windows.credentials import CredentialDialog, WindowsCredentialStore
from proxy_toggle.windows.tray import TrayWindow
from proxy_toggle.windows.wininet import WinInetProxyAdapter


def main() -> int:
    try:
        manager = ProxyManager(WinInetProxyAdapter())
        dialog = CredentialDialog(
            DiagnosticsEngine(manager).manual_proxy_endpoint, WindowsCredentialStore()
        )
        started = TrayWindow(manager, credential_dialog=dialog).run()
    except OSError, ProxyError, RuntimeError:
        print("ProxyToggle could not start or continue running.", file=sys.stderr)
        return 1
    if not started:
        print(
            "ProxyToggle is already running in this Windows session.", file=sys.stderr
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
