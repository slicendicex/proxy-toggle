from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from proxy_toggle.core.proxy import (
    ProxyError,
    ProxyManager,
    ProxyState,
    ProxyUpdateError,
)

CONFIG = ProxyState(
    enabled=False,
    server="http=proxy.example:8080;https=proxy.example:8443",
    bypass="*.example;<local>",
    pac_url="https://config.example/proxy.pac",
    pac_enabled=True,
    auto_detect=True,
)


class FakeAdapter:
    def __init__(self, state: ProxyState = CONFIG) -> None:
        self.state = state
        self.calls: list[tuple[str, ...]] = []
        self.write_fails = False
        self.notify_fails = False
        self.read_fails = False
        self.ignore_write = False
        self.readback_fails = False
        self.change_bypass = False

    def read_state(self) -> ProxyState:
        self.calls.append(("read",))
        if self.read_fails:
            raise ProxyError("Read failed.")
        return self.state

    def write_enabled(self, enabled: bool) -> None:
        self.calls.append(("write", str(enabled)))
        if self.write_fails:
            raise ProxyError("Write failed.")
        if not self.ignore_write:
            self.state = replace(self.state, enabled=enabled)

    def notify_changed(self) -> None:
        self.calls.append(("notify",))
        if self.change_bypass:
            self.state = replace(self.state, bypass="")
        if self.readback_fails:
            self.read_fails = True
        if self.notify_fails:
            raise ProxyError("Notification failed.")


def test_enable_disable_and_repeated_actions_preserve_configuration() -> None:
    adapter = FakeAdapter()
    manager = ProxyManager(adapter)
    assert manager.read_state() == CONFIG
    assert manager.enable() == replace(CONFIG, enabled=True)
    assert manager.enable() == replace(CONFIG, enabled=True)
    assert manager.disable() == CONFIG
    assert manager.disable() == CONFIG
    assert adapter.calls == [
        ("read",),
        ("read",),
        ("write", "True"),
        ("notify",),
        ("read",),
        ("read",),
        ("read",),
        ("write", "False"),
        ("notify",),
        ("read",),
        ("read",),
    ]


def test_toggle_uses_current_configuration_after_an_external_change() -> None:
    adapter = FakeAdapter()
    manager = ProxyManager(adapter)
    assert manager.read_state() == CONFIG
    adapter.state = replace(CONFIG, enabled=True, auto_detect=False)
    assert manager.toggle() == replace(CONFIG, auto_detect=False)


def test_concurrent_toggles_on_the_same_manager_serialize() -> None:
    adapter = FakeAdapter()
    manager = ProxyManager(adapter)
    ready = Barrier(2, timeout=5)

    def toggle() -> bool:
        ready.wait()
        return manager.toggle().enabled

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(toggle)
        second = pool.submit(toggle)
        assert sorted([first.result(), second.result()]) == [False, True]
    assert adapter.state == CONFIG
    assert adapter.calls == [
        ("read",),
        ("write", "True"),
        ("notify",),
        ("read",),
        ("read",),
        ("write", "False"),
        ("notify",),
        ("read",),
    ]


def test_enable_requires_a_configured_address() -> None:
    adapter = FakeAdapter(replace(CONFIG, server=" "))
    with pytest.raises(ProxyError, match="Configure a manual proxy address"):
        ProxyManager(adapter).toggle()
    assert adapter.calls == [("read",)]


def test_initial_read_failure_does_not_attempt_a_write() -> None:
    adapter = FakeAdapter()
    adapter.read_fails = True
    with pytest.raises(ProxyError, match="Read failed"):
        ProxyManager(adapter).enable()
    assert adapter.calls == [("read",)]


def test_write_failure_reads_back_without_notifying() -> None:
    adapter = FakeAdapter()
    adapter.write_fails = True
    with pytest.raises(ProxyUpdateError, match="Write failed") as exc:
        ProxyManager(adapter).enable()
    assert exc.value.observed_state == CONFIG
    assert adapter.calls == [("read",), ("write", "True"), ("read",)]


@pytest.mark.parametrize("readback_fails", [False, True])
def test_notification_failure_reports_observed_state_when_available(
    readback_fails: bool,
) -> None:
    adapter = FakeAdapter()
    adapter.notify_fails = True
    adapter.readback_fails = readback_fails
    with pytest.raises(ProxyUpdateError, match="Notification failed") as exc:
        ProxyManager(adapter).enable()
    if readback_fails:
        assert exc.value.observed_state is None
        assert "Could not verify" in str(exc.value)
    else:
        assert exc.value.observed_state == replace(CONFIG, enabled=True)
    assert adapter.calls[-2:] == [("notify",), ("read",)]


def test_readback_failure_reports_unknown_state() -> None:
    adapter = FakeAdapter()
    adapter.readback_fails = True
    with pytest.raises(ProxyUpdateError, match="Could not verify") as exc:
        ProxyManager(adapter).enable()
    assert exc.value.observed_state is None


@pytest.mark.parametrize("enable", [False, True])
def test_same_target_retries_failed_notification_without_rewriting(
    enable: bool,
) -> None:
    adapter = FakeAdapter(replace(CONFIG, enabled=not enable))
    manager = ProxyManager(adapter)
    action = manager.enable if enable else manager.disable
    adapter.notify_fails = True
    with pytest.raises(ProxyUpdateError, match="Notification failed"):
        action()

    adapter.calls.clear()
    with pytest.raises(ProxyUpdateError, match="Notification failed"):
        action()
    assert adapter.calls == [("read",), ("notify",), ("read",)]

    adapter.calls.clear()
    adapter.notify_fails = False
    assert action().enabled is enable
    assert adapter.calls == [("read",), ("notify",), ("read",)]

    adapter.calls.clear()
    assert action().enabled is enable
    assert adapter.calls == [("read",)]


@pytest.mark.parametrize(
    ("condition", "message", "expected"),
    [
        ("ignore_write", "did not retain", CONFIG),
        (
            "change_bypass",
            "Other proxy settings changed",
            replace(CONFIG, enabled=True, bypass=""),
        ),
    ],
)
def test_readback_mismatch_reports_observed_settings(
    condition: str, message: str, expected: ProxyState
) -> None:
    adapter = FakeAdapter()
    setattr(adapter, condition, True)
    with pytest.raises(ProxyUpdateError, match=message) as exc:
        ProxyManager(adapter).enable()
    assert exc.value.observed_state == expected


def test_snapshot_repr_omits_configuration_text() -> None:
    assert "example" not in repr(CONFIG)
    assert "<local>" not in repr(CONFIG)
