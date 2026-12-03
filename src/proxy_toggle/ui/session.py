"""Presentation state and the explicit service boundary for Layer 05."""

from dataclasses import dataclass
from typing import Literal, Protocol

TrayStatus = Literal["connected", "unchecked", "warning", "error", "off"]


@dataclass(frozen=True, slots=True)
class ConnectionView:
    enabled: bool | None
    icon: TrayStatus
    status: str
    response_time: str = "—"
    last_check: str = "—"
    busy: bool = False
    revision: int = 0

    @property
    def proxy_label(self):
        return {
            True: "Proxy enabled",
            False: "Proxy disabled",
            None: "Proxy state unknown",
        }[self.enabled]

    @property
    def tooltip(self):
        parts = [self.proxy_label]
        if self.status != "—":
            parts.append(self.status)
        if self.response_time != "—":
            parts.append(f"Response time: {self.response_time}")
        if self.last_check != "—":
            parts.append(f"Last check: {self.last_check}")
        return " · ".join(parts)

    @property
    def facts(self):
        return (
            ("Connection", self.status),
            ("Response time", self.response_time),
            ("Last check", self.last_check),
        )


class GuiServices(Protocol):
    """Nonblocking requests consumed on the GUI thread."""

    def connection(self) -> ConnectionView: ...
    def request_proxy_enabled(self, enabled: bool, revision: int) -> None: ...


@dataclass(slots=True)
class GuiPreferences:
    theme: Literal["dark", "light"] = "dark"
    auto_checks: bool = False
    interval: str = "1 minute"
    launch_at_startup: bool = False
