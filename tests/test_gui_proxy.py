import sys
from dataclasses import replace
from threading import Event
from unittest.mock import ANY, Mock

import pytest

from proxy_toggle.core.proxy import (
    ProxyError,
    ProxyManager,
    ProxyState,
    ProxyUpdateError,
)
from proxy_toggle.ui.live_proxy import LiveProxyServices

OFF = ProxyState(
    False,
    "proxy.example.invalid:8080",
    "<local>",
    "https://example.invalid/proxy.pac",
    True,
    True,
    16,
)


@pytest.fixture
def live():
    adapter = Mock()
    state = OFF

    def write(enabled):
        nonlocal state
        state = replace(state, enabled=enabled)

    adapter.read_state.side_effect = lambda: state
    adapter.write_enabled.side_effect = write
    services = LiveProxyServices(ProxyManager(adapter))
    try:
        yield services, adapter
    finally:
        services.close()


def finish(services):
    # Wait for the test worker without surfacing its exception on the test thread.
    services._job.exception(timeout=5)
    assert services.finish()
    return services.connection()


def test_live_startup_actions_and_no_inferred_connectivity(live):
    services, adapter = live
    assert services.connection().enabled is None
    services.refresh()
    off = finish(services)
    assert (off.icon, off.status) == ("off", "—")
    adapter.write_enabled.assert_not_called()
    services.request_proxy_enabled(True, off.revision)
    on = finish(services)
    assert (on.icon, on.status) == ("unchecked", "Not checked")
    assert (on.response_time, on.last_check) == ("—", "—")
    assert adapter.read_state() == replace(OFF, enabled=True)
    services.request_proxy_enabled(False, on.revision)
    assert finish(services).icon == "off"
    assert adapter.read_state() == OFF


@pytest.mark.parametrize(
    "changed",
    [
        {"enabled": True},
        {"server": "different.invalid:8080"},
        {"bypass": "different"},
        {"pac_url": "https://different.invalid/proxy.pac"},
        {"pac_enabled": False},
        {"auto_detect": False},
        {"other_flags": 32},
    ],
)
def test_stale_action_detects_external_configuration_change(live, changed):
    services, adapter = live
    services.refresh()
    old = finish(services)
    adapter.read_state.side_effect = None
    adapter.read_state.return_value = replace(OFF, **changed)
    services.request_proxy_enabled(True, old.revision)
    new = finish(services)
    assert new.revision > old.revision
    adapter.write_enabled.assert_not_called()
    adapter.notify_changed.assert_not_called()
    services.request_proxy_enabled(True, old.revision)
    assert not services.connection().busy


def test_serializes_requests_and_recovers_after_read_failure(live):
    services, adapter = live
    services.refresh()
    off = finish(services)
    started, release = Event(), Event()

    def read():
        started.set()
        assert release.wait(5)
        raise ProxyError("sensitive details")

    adapter.read_state.side_effect = read
    services.refresh()
    try:
        assert started.wait(5)
        assert services.connection() == off and not services.refresh()
    finally:
        release.set()
    assert finish(services).status == "Proxy state unavailable"
    adapter.write_enabled.assert_not_called()
    adapter.read_state.side_effect = None
    adapter.read_state.return_value = OFF
    services.refresh()
    assert finish(services).status == "—"


@pytest.mark.parametrize("external_change", [False, True])
def test_toggle_during_passive_poll_is_serialized_and_revalidated(
    live, external_change
):
    services, adapter = live
    services.refresh()
    old = finish(services)
    entered, release = Event(), Event()
    read = adapter.read_state.side_effect
    observed = replace(OFF, bypass="external") if external_change else OFF

    def paused_read():
        entered.set()
        assert release.wait(5)
        if external_change:
            return observed
        return read()

    adapter.read_state.side_effect = paused_read
    assert services.refresh()
    try:
        assert entered.wait(5)
        assert services.connection() == old
        services.request_proxy_enabled(True, old.revision)
        assert services.connection().busy and not services.refresh()
        services.request_proxy_enabled(True, old.revision)
        adapter.write_enabled.assert_not_called()
    finally:
        release.set()
    assert finish(services).enabled is not external_change
    assert adapter.write_enabled.call_count == (0 if external_change else 1)


def test_failed_write_uses_observed_state_and_refresh_retains_error():
    manager = Mock(spec=ProxyManager)
    manager.read_state.return_value = OFF
    manager.set_enabled_if_current.side_effect = ProxyUpdateError("private", OFF)
    services = LiveProxyServices(manager)
    try:
        services.refresh()
        off = finish(services)
        services.request_proxy_enabled(True, off.revision)
        assert finish(services).status == "Update failed"
        services.refresh()
        assert finish(services).status == "Update failed"
    finally:
        services.close()


def test_pending_write_rejects_additional_work():
    manager = Mock(spec=ProxyManager)
    manager.read_state.return_value = OFF
    started, release = Event(), Event()

    def write(enabled, expected, *, stopping):
        started.set()
        assert release.wait(5)
        assert expected == OFF
        return replace(expected, enabled=enabled)

    manager.set_enabled_if_current.side_effect = write
    services = LiveProxyServices(manager)
    try:
        services.refresh()
        off = finish(services)
        services.request_proxy_enabled(True, off.revision)
        assert started.wait(5)
        assert not services.refresh()
        services.request_proxy_enabled(True, off.revision)
        release.set()
        assert finish(services).status == "Not checked"
        manager.set_enabled_if_current.assert_called_once_with(True, OFF, stopping=ANY)
        manager.read_state.assert_called_once()
    finally:
        release.set()
        services.close()


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows GUI bindings")
@pytest.mark.parametrize("phase", ["queued", "revalidating", "writing"])
def test_exit_closes_proxy_write_admission(live, phase):
    pytest.importorskip("customtkinter")
    from proxy_toggle.ui.application import GuiApplication

    services, adapter = live
    assert services.refresh()
    off = finish(services)
    entered, release = Event(), Event()
    target = adapter.write_enabled if phase == "writing" else adapter.read_state
    original = target.side_effect

    def paused(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)

    target.side_effect = paused
    if phase == "queued":
        assert services.refresh()
        assert entered.wait(5)
    services.request_proxy_enabled(True, off.revision)
    job = services._job
    app = GuiApplication.__new__(GuiApplication)
    app.live = services
    app.root = Mock()
    try:
        assert entered.wait(5)
        app.action("exit")
        app.root.quit.assert_called_once()
        was_cancelled = job.cancelled()
    finally:
        release.set()
        if not job.cancelled():
            job.result(timeout=5)
    if phase == "writing":
        adapter.write_enabled.assert_called_once_with(True)
        adapter.notify_changed.assert_called_once()
        assert job.result().enabled
    else:
        adapter.write_enabled.assert_not_called()
        adapter.notify_changed.assert_not_called()
    assert was_cancelled == (phase == "queued")
    assert (
        not services.finish()
        and not services.refresh()
        and not services.request_check()
    )
    services.request_proxy_enabled(True, off.revision)
    assert services._job is job


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows GUI bindings")
@pytest.mark.parametrize("phase", ["queued", "revalidating"])
def test_exit_state_and_worker_admission_close_together(monkeypatch, live, phase):
    pytest.importorskip("customtkinter")
    from proxy_toggle.ui.application import GuiApplication

    services, adapter = live
    assert services.refresh()
    off = finish(services)
    entered, release = Event(), Event()
    read = adapter.read_state.side_effect

    def paused_read():
        entered.set()
        assert release.wait(5)
        return read()

    adapter.read_state.side_effect = paused_read
    if phase == "queued":
        assert services.refresh()
        assert entered.wait(5)
    services.request_proxy_enabled(True, off.revision)
    job = services._job
    app = GuiApplication.__new__(GuiApplication)
    app.live = services
    app.root = Mock()
    transitions = []

    def release_after_exit(step):
        def advance():
            if app.exiting and not release.is_set():
                transitions.append(step.__name__)
                release.set()
                job.result(timeout=5)
            step()

        return advance

    try:
        assert entered.wait(5)
        with monkeypatch.context() as patch:
            patch.setattr(
                services, "begin_shutdown", release_after_exit(services.begin_shutdown)
            )
            patch.setattr(
                services, "cancel_check", release_after_exit(services.cancel_check)
            )
            app.action("exit")
        assert transitions
        adapter.write_enabled.assert_not_called()
        adapter.notify_changed.assert_not_called()
    finally:
        release.set()


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows GUI bindings")
def test_native_settings_routing_and_failure(monkeypatch, live):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from proxy_toggle.ui import application

    popup = Mock()
    monkeypatch.setattr(application, "TrayPopup", Mock(return_value=popup))
    launch = Mock(side_effect=[None, OSError("Shell failed")])
    monkeypatch.setattr(application.os, "startfile", launch)
    app = application.GuiApplication(Mock(), live[0], Mock())
    for command in ("diagnostics", "automatic_check"):
        app.action(command)
    popup.open_panel.assert_not_called()
    app.action("windows_proxy")
    launch.assert_called_once_with("ms-settings:network-proxy")
    popup.hide.assert_called_once_with()
    app.action("windows_proxy")
    popup.open_panel.assert_called_once_with("windows_proxy")


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows GUI bindings")
def test_open_popup_preserves_hover_and_focus_across_polls(monkeypatch, live):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from proxy_toggle.ui.application import GuiApplication
    from proxy_toggle.ui.windows import HiddenRoot
    from proxy_toggle.windows.geometry import bounds
    from proxy_toggle.windows.startup import StartupState

    services, adapter = live
    services.refresh()
    finish(services)
    root = HiddenRoot()
    root.withdraw()
    tray = Mock()
    tray.next_event.return_value = None
    startup = Mock()
    startup.read.return_value = StartupState(True, False, False, "Disabled in Windows")
    app = GuiApplication(tray, services, root, startup=startup)
    ui = app.popup
    try:
        ui.show((490, 510), interactive=False)
        root.update_idletasks()
        ui.focus_main(1)
        window = ui.host
        rectangle = bounds(ui.hwnd)
        button = ui.actions["toggle"]
        button._on_enter()
        hover_color = button.cget("hover_color")

        def assert_preserved():
            assert ui.host is window and ui.popup_open
            assert bounds(ui.hwnd) == rectangle and ui.main_index == 0
            assert button._canvas.itemcget("inner_parts", "fill") == hover_color
            assert button.cget("border_width") == 1

        def poll():
            tray.next_event.side_effect = (("refresh", None), None)
            app.drain()
            tray.next_event.side_effect = None

        assert_preserved()
        widgets = (
            ui.mark,
            ui.dot,
            ui.status,
            *ui.buttons,
            *(label for pair in ui.facts for label in pair),
        )
        with monkeypatch.context() as patch:
            for widget in widgets:
                patch.setattr(widget, "configure", Mock(wraps=widget.configure))
            for _ in range(2):
                poll()
                assert_preserved()
                services._job.result(timeout=5)
                app.drain()
                assert_preserved()
            for widget in widgets:
                widget.configure.assert_not_called()

            adapter.read_state.side_effect = None
            adapter.read_state.return_value = replace(OFF, enabled=True)
            poll()
            services._job.result(timeout=5)
            app.drain()
            assert_preserved()
            assert button.cget("text") == "Disable proxy"
            assert ui.facts[0][1].cget("text") == "Not checked"
            ui.actions["settings"].configure.assert_not_called()
            ui.facts[-1][1].configure.assert_not_called()
            ui.actions["toggle"].configure.assert_called_once_with(text="Disable proxy")
            ui.actions["diagnostics"].configure.assert_any_call(state="normal")

        # A real busy transition redraws the affected button. Hover returns
        # on re-enable without another mouse-enter event.
        adapter.write_enabled.side_effect = lambda enabled: setattr(
            adapter.read_state, "return_value", replace(OFF, enabled=enabled)
        )
        button.invoke()
        assert button.cget("state") == "disabled"
        services._job.result(timeout=5)
        app.drain()
        assert button.cget("state") == "normal"
        assert_preserved()

        ui.open_panel("settings")
        panel = ui.detail
        panel.automatic_switch.toggle()
        panel.interval_selector.invoke()
        choices = panel.choices
        assert choices is not None
        panel.focus_step(1)
        focused = panel.controls[panel.index]
        rect = bounds(panel.hwnd)
        switch = panel.startup_switch
        remove = next(
            control
            for control in panel.controls
            if control.cget("text") == "Remove startup entry"
        )
        with monkeypatch.context() as patch:
            for widget, method in (
                (switch, "configure"),
                (switch, "deselect"),
                (remove, "pack"),
            ):
                patch.setattr(widget, method, Mock(wraps=getattr(widget, method)))
            poll()
            services._job.result(timeout=5)
            app.drain()
            switch.configure.assert_not_called()
            switch.deselect.assert_not_called()
            remove.pack.assert_not_called()
            assert ui.detail is panel and panel.choices is choices
            assert bounds(panel.hwnd) == rect
            assert panel.controls[panel.index] is focused

            startup.read.return_value = StartupState(True, True, True)
            poll()
            assert switch.get() and switch.cget("state") == "normal"
            assert ui.detail is panel and panel.choices is choices
            assert panel.controls[panel.index] is focused
    finally:
        ui.close()
        root.destroy()
