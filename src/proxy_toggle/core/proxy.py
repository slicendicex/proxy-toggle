"""Read and change configured manual proxy state."""

from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ProxyState:
    """A configuration snapshot. Text settings are omitted from its repr."""

    enabled: bool
    server: str = field(repr=False)
    bypass: str = field(repr=False)
    pac_url: str = field(repr=False)
    pac_enabled: bool
    auto_detect: bool
    # Connection flags without dedicated snapshot fields.
    other_flags: int = 0


class ProxyError(RuntimeError):
    """The current configuration could not be read or changed."""


class ProxyUpdateError(ProxyError):
    """An attempted change failed or could not be fully verified."""

    def __init__(self, message: str, observed_state: ProxyState | None) -> None:
        super().__init__(message)
        self.observed_state = observed_state


class ProxyAdapter(Protocol):
    def read_state(self) -> ProxyState: ...

    def write_enabled(self, enabled: bool) -> None: ...

    def notify_changed(self) -> None: ...


class ProxyManager:
    def __init__(self, adapter: ProxyAdapter) -> None:
        self._adapter = adapter
        self._lock = Lock()
        self._notification_pending = False

    def read_state(self) -> ProxyState:
        with self._lock:
            return self._adapter.read_state()

    def enable(self) -> ProxyState:
        return self._update(True)

    def disable(self) -> ProxyState:
        return self._update(False)

    def toggle(self) -> ProxyState:
        return self._update(None)

    def _update(self, enabled: bool | None) -> ProxyState:
        with self._lock:
            before = self._adapter.read_state()
            if enabled is None:
                enabled = not before.enabled
            changing = enabled != before.enabled
            if not changing and not self._notification_pending:
                return before
            if changing and enabled and not before.server.strip():
                raise ProxyError(
                    "Configure a manual proxy address in Windows before enabling it."
                )

            failure = None
            try:
                if changing:
                    self._adapter.write_enabled(enabled)
                    self._notification_pending = True
                self._adapter.notify_changed()
                self._notification_pending = False
            except ProxyError as error:
                failure = error

            try:
                observed = self._adapter.read_state()
            except ProxyError as error:
                message = f"Could not verify the manual proxy state: {error}"
                if failure is not None:
                    message = f"{failure} {message}"
                raise ProxyUpdateError(message, None) from error

            if failure is not None:
                raise ProxyUpdateError(str(failure), observed) from failure
            if observed.enabled != enabled:
                raise ProxyUpdateError(
                    "Windows did not retain the requested proxy state.", observed
                )
            if observed != replace(before, enabled=enabled):
                raise ProxyUpdateError(
                    "Other proxy settings changed during the update.", observed
                )
            return observed
