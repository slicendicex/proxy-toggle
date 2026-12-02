"""Tray presentation and bounded background access to the proxy manager."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace

from proxy_toggle.core.proxy import (
    ProxyError,
    ProxyManager,
    ProxyState,
    ProxyUpdateError,
)


@dataclass(frozen=True, slots=True)
class TrayView:
    enabled: bool | None = None
    error: bool = False

    @property
    def tooltip(self) -> str:
        state = {True: "on", False: "off", None: "unavailable"}[self.enabled]
        suffix = " (operation failed)" if self.error else ""
        return f"ProxyToggle - Manual proxy {state}{suffix}"


class TrayController:
    """Accept events on the UI thread. Only the worker calls the manager."""

    def __init__(
        self,
        manager: ProxyManager,
        wake: Callable[[], None],
        display: Callable[[TrayView], None],
    ) -> None:
        self._manager = manager
        self._wake = wake
        self._display = display
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="proxy")
        self._job: Future[TrayView] | None = None
        self._changing = False
        self._pending: Callable[[], ProxyState] | None = None
        self._closing = False
        self._action_error = False
        self.view = TrayView()

    def refresh(self) -> None:
        if not self._closing and self._job is None:
            self._start(self._manager.read_state, changing=False)

    def set_enabled(self, enabled: bool) -> None:
        self._request_change(self._manager.enable if enabled else self._manager.disable)

    def finish(self) -> None:
        if self._closing or self._job is None or not self._job.done():
            return
        result = self._job.result()
        self._job = None
        if self._changing:
            self._action_error = result.error
        elif self._action_error:
            result = replace(result, error=True)
        pending, self._pending = self._pending, None
        if pending is not None:
            self._start(pending, changing=True)
        if result != self.view:
            self.view = result
            self._display(result)

    def begin_shutdown(self) -> None:
        self._closing = True
        self._pending = None
        if self._job is not None:
            self._job.cancel()

    def close(self) -> None:
        self.begin_shutdown()
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _request_change(self, action: Callable[[], ProxyState]) -> None:
        if self._closing:
            return
        if self._job is None:
            self._start(action, changing=True)
        elif not self._changing and self._pending is None:
            self._pending = action

    def _start(self, action: Callable[[], ProxyState], *, changing: bool) -> None:
        self._changing = changing
        self._job = self._executor.submit(self._run_action, action, changing)
        self._job.add_done_callback(lambda _: self._wake())

    def _run_action(self, action: Callable[[], ProxyState], changing: bool) -> TrayView:
        try:
            state = action()
        except ProxyUpdateError as error:
            state = error.observed_state
            return TrayView(state.enabled if state is not None else None, error=True)
        except ProxyError:
            if changing:
                try:
                    return TrayView(self._manager.read_state().enabled, error=True)
                except ProxyError:
                    pass
            return TrayView(error=True)
        return TrayView(state.enabled)
