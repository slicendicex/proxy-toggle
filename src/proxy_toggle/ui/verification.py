"""Synchronous operations for the live GUI worker, with no Tk dependencies."""

from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from threading import Event

from proxy_toggle.core.proxy import ProxyState
from proxy_toggle.diagnostics.engine import (
    ConfigurationReader,
    DiagnosticsEngine,
    NetworkRequest,
    Route,
)
from proxy_toggle.diagnostics.probe import ProxyReply, probe
from proxy_toggle.ui.session import TrayStatus

CHECK_URL = "https://example.com/"
CHECK_TIMEOUT = 5


class ContextChanged(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Verification:
    status: str
    icon: TrayStatus = "warning"
    response_time: str = "—"
    checked_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))


class PinnedReader:
    def __init__(
        self, source: ConfigurationReader, snapshot: ProxyState, cancelled: Event
    ):
        self.source, self.snapshot, self.cancelled = source, snapshot, cancelled

    def read_state(self) -> ProxyState:
        if self.cancelled.is_set():
            raise ContextChanged
        observed = self.source.read_state()
        if self.cancelled.is_set() or self.snapshot != observed:
            raise ContextChanged
        return observed


class VerificationOperations:
    def __init__(
        self,
        reader: ConfigurationReader,
        *,
        transport=partial(probe, proxy_response_only=True),
        url=CHECK_URL,
    ):
        self.reader, self.transport, self.url = reader, transport, url

    def check(self, snapshot: ProxyState, cancelled: Event) -> Verification:
        reader = PinnedReader(self.reader, snapshot, cancelled)
        report = DiagnosticsEngine(reader, self.transport).run(
            NetworkRequest(Route.MANUAL_PROXY, self.url, CHECK_TIMEOUT)
        )
        reader.read_state()
        result = report.connectivity
        if result is None:
            return Verification("Invalid proxy setup")

        ms = result.proxy_response_ms
        elapsed = f"{ms:.0f} ms" if ms is not None else "—"
        if result.proxy_reply is ProxyReply.REACHABLE:
            return Verification("Reachable", "connected", elapsed)
        if result.proxy_reply is ProxyReply.UNEXPECTED:
            return Verification("Unexpected response", response_time=elapsed)
        if result.proxy_reply is ProxyReply.UNVERIFIED_TLS:
            return Verification("Certificate unverified")
        return Verification("Unreachable", "error")
