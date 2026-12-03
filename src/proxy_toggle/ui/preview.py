"""In-memory adapter for reviewing the v1.0 tray."""

from datetime import datetime

from proxy_toggle.ui.session import ConnectionView


class PreviewServices:
    def __init__(self) -> None:
        self._connection = ConnectionView(True, "unchecked", "Not checked")

    def connection(self) -> ConnectionView:
        return self._connection

    def request_proxy_enabled(self, enabled: bool, revision: int) -> None:
        self._connection = (
            ConnectionView(True, "unchecked", "Not checked")
            if enabled
            else ConnectionView(False, "off", "—")
        )

    def check_connection(self) -> None:
        if self._connection.enabled:
            self._connection = ConnectionView(
                True,
                "connected",
                "Reachable",
                "233 ms",
                datetime.now().strftime("%H:%M:%S"),
            )

    def proxy_endpoint(self) -> str:
        return "proxy.example.invalid:8080"
