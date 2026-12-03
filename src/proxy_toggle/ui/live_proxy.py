"""Asynchronous WinINet snapshots for the CustomTkinter tray."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event

from proxy_toggle.core.proxy import ProxyManager, ProxyState, ProxyUpdateError
from proxy_toggle.ui.session import ConnectionView
from proxy_toggle.ui.verification import (
    ContextChanged,
    Verification,
    VerificationOperations,
)


@dataclass(frozen=True, slots=True)
class _Observation:
    snapshot: ProxyState | None
    verification: Verification | None = None


class LiveProxyServices:
    def __init__(
        self, manager: ProxyManager, operations: VerificationOperations | None = None
    ) -> None:
        self._manager = manager
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gui-proxy")
        self._job: Future[ProxyState | _Observation] | None = None
        self._refreshing = False
        self._snapshot: ProxyState | None = None
        self._revision = 0
        self._writing = False
        self._write_failed = False
        self._read_failed = False
        self._operations = operations
        self._verification: Verification | None = None
        self._checking = False
        self._automatic = False
        self._cancelled = Event()
        self._stopping = Event()

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    @property
    def checking(self) -> bool:
        return self._checking and not self._cancelled.is_set()

    def connection(self) -> ConnectionView:
        state = self._snapshot
        busy = self._job is not None and not self._refreshing
        if state is None:
            status = (
                "Proxy state unavailable"
                if self._read_failed
                else "Reading proxy state…"
            )
            return ConnectionView(
                None,
                "warning",
                status,
                busy=busy,
                revision=self._revision,
            )
        icon = "unchecked" if state.enabled else "off"
        status = "Not checked" if state.enabled else "—"
        if state.enabled and self._checking:
            status = "Checking…" if self.checking else "Cancelling…"
        elif state.enabled and (verified := self._verification) is not None:
            return ConnectionView(
                True,
                verified.icon,
                verified.status,
                verified.response_time,
                verified.checked_at,
                busy,
                self._revision,
            )
        elif self._write_failed:
            icon, status = ("warning" if state.enabled else "off"), "Update failed"
        return ConnectionView(
            state.enabled, icon, status, busy=busy, revision=self._revision
        )

    def refresh(self) -> bool:
        if self.stopping or self._job is not None:
            return False
        self._job = self._worker.submit(self._manager.read_state)
        self._refreshing = True
        return True

    def request_proxy_enabled(self, enabled: bool, revision: int) -> None:
        state = self._snapshot
        if (
            self.stopping
            or (self._job is not None and not self._refreshing)
            or state is None
            or revision != self._revision
            or enabled == state.enabled
        ):
            return
        self._writing = True
        self._job = self._worker.submit(
            self._manager.set_enabled_if_current,
            enabled,
            state,
            stopping=self._stopping,
        )
        # The single worker finishes any read first. The action revalidates
        # against its own snapshot, so an earlier read cannot authorize it.
        self._refreshing = False

    def request_check(self, *, automatic=False) -> bool:
        state = self._snapshot
        if (
            self.stopping
            or (self._job is not None and not self._refreshing)
            or self._operations is None
            or state is None
            or not state.enabled
        ):
            return False
        self._verification = None
        self._checking = True
        self._automatic = automatic
        self._cancelled = Event()
        self._job = self._worker.submit(self._run_check, state, self._cancelled)
        self._refreshing = False
        return True

    def cancel_check(self) -> None:
        if self._checking:
            self._cancelled.set()

    def cancel_automatic_check(self) -> None:
        if self._checking and self._automatic:
            self._cancelled.set()

    def _run_check(self, state: ProxyState, cancelled: Event) -> _Observation:
        verified = None
        try:
            verified = self._operations.check(state, cancelled)
        except ContextChanged:
            pass
        except Exception:
            verified = Verification("Check failed", "error")
        try:
            observed = self._manager.read_state()
        except Exception:
            observed = None
        current = observed == state and not cancelled.is_set()
        return _Observation(observed, verified if current else None)

    def finish(self) -> bool:
        if self.stopping or self._job is None or not self._job.done():
            return False
        details = None
        try:
            observed = self._job.result()
        except Exception as error:
            observed = (
                error.observed_state if isinstance(error, ProxyUpdateError) else None
            )
            if self._writing:
                self._write_failed = True
            self._read_failed = observed is None
        else:
            if isinstance(observed, _Observation):
                details, observed = observed, observed.snapshot
            self._read_failed = observed is None
            if self._writing:
                self._write_failed = False
        if observed != self._snapshot:
            # Invalidate controls and any status tied to the previous full snapshot.
            self._revision += 1
            self._snapshot = observed
            self._verification = None
        if details and details.verification and not self._cancelled.is_set():
            self._verification = details.verification
        self._job = None
        self._refreshing = False
        self._writing = False
        self._checking = False
        self._automatic = False
        return True

    def begin_shutdown(self) -> None:
        self._stopping.set()
        self.cancel_check()
        if self._job is not None:
            self._job.cancel()

    def close(self) -> None:
        self.begin_shutdown()
        self._worker.shutdown(wait=True, cancel_futures=True)
