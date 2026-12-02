import ctypes
import sys
from queue import Queue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from proxy_toggle.core.proxy import ProxyError, ProxyUpdateError
from proxy_toggle.ui.tray import TrayController, TrayView
from proxy_toggle.windows import tray


@pytest.fixture
def controller():
    manager = Mock()
    manager.read_state.return_value = SimpleNamespace(enabled=False)
    manager.enable.return_value = SimpleNamespace(enabled=True)
    wake = Queue()
    display = Mock()
    ui = TrayController(manager, lambda: wake.put(None), display)

    def finish():
        wake.get(timeout=5)
        ui.finish()

    yield ui, manager, finish, display
    ui.close()


def test_external_refresh_only_updates_changed_display(controller):
    ui, manager, finish, display = controller
    ui.refresh()
    finish()
    display.assert_called_once_with(TrayView(False))
    ui.refresh()
    finish()
    assert display.call_count == 1
    manager.read_state.return_value = SimpleNamespace(enabled=True)
    ui.refresh()
    finish()
    assert ui.view == TrayView(True)
    assert ui.view.tooltip == "ProxyToggle - Manual proxy on"


def test_command_during_read_queues_one_enable(controller):
    ui, manager, finish, _ = controller
    release = Event()
    manager.read_state.side_effect = lambda: SimpleNamespace(
        enabled=not release.wait(5)
    )
    try:
        ui.refresh()
        ui.set_enabled(True)
        ui.set_enabled(True)
        ui.refresh()
        manager.enable.assert_not_called()
    finally:
        release.set()
    finish()
    finish()
    manager.read_state.assert_called_once_with()
    manager.enable.assert_called_once_with()
    assert ui.view == TrayView(True)


def test_commands_during_enable_do_not_queue_more_writes(controller):
    ui, manager, finish, _ = controller
    release = Event()
    manager.enable.side_effect = lambda: SimpleNamespace(enabled=release.wait(5))
    try:
        ui.set_enabled(True)
        ui.set_enabled(True)
        ui.refresh()
    finally:
        release.set()
    finish()
    manager.enable.assert_called_once_with()
    manager.read_state.assert_not_called()


def test_error_shows_observed_state_without_sensitive_details(controller):
    ui, manager, finish, _ = controller
    manager.enable.side_effect = ProxyUpdateError(
        "sensitive", SimpleNamespace(enabled=True)
    )
    ui.set_enabled(True)
    finish()
    assert ui.view == TrayView(True, error=True)
    assert "sensitive" not in ui.view.tooltip

    manager.read_state.side_effect = ProxyError("sensitive")
    ui.refresh()
    finish()
    assert ui.view == TrayView(error=True)


def test_successful_poll_keeps_warning_until_a_successful_user_action(controller):
    ui, manager, finish, _ = controller
    manager.enable.side_effect = ProxyUpdateError(
        "notification failed", SimpleNamespace(enabled=True)
    )
    ui.set_enabled(True)
    finish()
    assert ui.view == TrayView(True, error=True)

    ui.refresh()
    finish()
    assert ui.view == TrayView(False, error=True)
    manager.enable.assert_called_once_with()

    manager.enable.side_effect = None
    ui.set_enabled(True)
    finish()
    assert ui.view == TrayView(True)


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
@pytest.mark.parametrize("exit_from_menu", [False, True])
def test_shutdown_discards_waiting_command_and_ignores_late_events(
    controller, exit_from_menu
):
    ui, manager, finish, _ = controller
    window = tray.TrayWindow(manager)
    window._controller.close()
    window._controller = ui
    window._quit = Mock()
    window._notify = Mock(return_value=True)
    window._visible = True
    window._icon_rect = Mock(return_value=0)
    window._new_menu = Mock(return_value=1)
    window._append = Mock(return_value=True)
    window._foreground = Mock(return_value=True)
    window._popup = Mock(return_value=tray._ENABLE)
    window._post = Mock(return_value=True)
    window._destroy_menu = Mock(return_value=True)

    started = Event()
    release = Event()

    def blocked_read():
        started.set()
        assert release.wait(5)
        return SimpleNamespace(enabled=False)

    manager.read_state.side_effect = blocked_read
    try:
        ui.refresh()
        assert started.wait(5)
        window._handle(None, tray._TRAY_EVENT, 0, 0x0001007B)
        if exit_from_menu:
            window._popup.return_value = tray._EXIT
            window._show_menu()
        else:
            window._handle(None, 0x0010, 0, 0)
        window._quit.assert_called_once_with(0)
    finally:
        release.set()

    finish()
    window._handle(None, tray._TRAY_EVENT, 0, 0x0001007B)
    window._handle(None, 0x0113, tray._TIMER, 0)
    ui.close()
    manager.enable.assert_not_called()
    manager.read_state.assert_called_once_with()


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
def test_menu_enable_keeps_enabled_state_after_external_change(controller):
    ui, manager, finish, _ = controller
    window = tray.TrayWindow(manager)
    window._controller.close()
    window._controller = ui
    ui.view = TrayView(False)
    window._new_menu = Mock(return_value=1)
    window._append = Mock(return_value=True)
    window._icon_rect = Mock(return_value=0)
    window._foreground = Mock(return_value=True)
    window._post = Mock(return_value=True)
    window._notify = Mock(return_value=True)
    window._destroy_menu = Mock(return_value=True)
    saved = SimpleNamespace(enabled=False)
    manager.enable.return_value = saved

    def toggle():
        saved.enabled = not saved.enabled
        return saved

    def select_enable(*args):
        saved.enabled = True
        return 1

    manager.toggle.side_effect = toggle
    window._popup = Mock(side_effect=select_enable)
    window._show_menu()
    finish()

    assert window._append.call_args_list[1].args[-1] == "Enable manual proxy"
    assert saved.enabled
    manager.enable.assert_called_once_with()
    manager.toggle.assert_not_called()


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
def test_timer_restores_missing_icon_without_restart_message():
    window = tray.TrayWindow(Mock())
    window._controller.close()
    window._controller = Mock(view=TrayView(False))
    window._visible = True
    window._notify = Mock(side_effect=lambda operation, _: operation != 1)

    window._handle(None, 0x0113, tray._TIMER, 0)

    assert [call.args[0] for call in window._notify.call_args_list] == [1, 0, 4]
    assert window._visible


@pytest.mark.skipif(sys.platform != "win32", reason="requires the native Windows mutex")
def test_second_instance_does_not_create_a_window(monkeypatch):
    monkeypatch.setattr(tray, "_MUTEX", tray._MUTEX + ".Test")
    owner = tray.TrayWindow(Mock())
    contender = tray.TrayWindow(Mock())
    contender._run_window = Mock()
    handle = owner._create_mutex(None, False, tray._MUTEX)
    assert handle and ctypes.get_last_error() != 183
    try:
        assert contender.run() is False
        contender._run_window.assert_not_called()
    finally:
        assert owner._close_handle(handle)


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
def test_shell_callbacks_and_icon_recreation():
    window = tray.TrayWindow(Mock())
    window._controller.close()
    window._controller = Mock(view=TrayView(False))
    window._show_menu = Mock()
    window._notify = Mock(return_value=True)
    window._quit = Mock()

    for event in (0x0201, 0x0202, 0x0203, 0x0202, 0x0400, 0x0401):
        window._handle(None, tray._TRAY_EVENT, 0, 0x10000 | event)
    assert window._controller.method_calls == []
    window._show_menu.assert_not_called()
    window._handle(None, tray._TRAY_EVENT, 0, 0x0001007B)
    window._show_menu.assert_called_once_with()
    window._handle(None, window._taskbar_created, 0, 0)
    assert [call.args[0] for call in window._notify.call_args_list] == [0, 4]
    window._handle(None, 0x0010, 0, 0)
    window._quit.assert_called_once_with(0)


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
@pytest.mark.parametrize("choice", [tray._ENABLE, tray._DISABLE, tray._EXIT])
def test_context_menu_dispatches_selection_and_releases_menu(choice):
    window = tray.TrayWindow(Mock())
    window._controller.close()
    window._controller = Mock(view=TrayView(True))
    window._new_menu = Mock(return_value=123)
    window._append = Mock(return_value=True)
    window._foreground = Mock(return_value=True)
    window._icon_rect = Mock(return_value=0)
    window._popup = Mock(return_value=choice)
    window._post = Mock(return_value=True)
    window._notify = Mock(return_value=True)
    window._quit = Mock()
    window._destroy_menu = Mock(return_value=True)

    window._show_menu()

    assert [call.args[-1] for call in window._append.call_args_list] == [
        "ProxyToggle - Manual proxy on",
        "Enable manual proxy",
        "Disable manual proxy",
        "Exit",
    ]
    if choice in (tray._ENABLE, tray._DISABLE):
        window._controller.set_enabled.assert_called_once_with(choice == tray._ENABLE)
    else:
        window._controller.set_enabled.assert_not_called()
    window._controller.toggle.assert_not_called()
    assert window._quit.call_count == (choice == tray._EXIT)
    window._destroy_menu.assert_called_once_with(123)


@pytest.mark.skipif(
    sys.platform != "win32", reason="requires native Windows tray bindings"
)
@pytest.mark.parametrize("delete", [False, True])
def test_context_menu_opens_exact_credential_action(delete):
    dialog = Mock()
    window = tray.TrayWindow(Mock(), credential_dialog=dialog)
    window._controller.close()
    window._window = 19
    window._new_menu = Mock(return_value=123)
    window._append = Mock(return_value=True)
    window._foreground = Mock(return_value=True)
    window._icon_rect = Mock(return_value=0)
    choice = tray._DELETE_CREDENTIALS if delete else tray._SAVE_CREDENTIALS
    window._popup = Mock(return_value=choice)
    window._post = Mock(return_value=True)
    window._notify = Mock(return_value=True)
    window._destroy_menu = Mock(return_value=True)

    window._show_menu()

    labels = {call.args[2]: call.args[3] for call in window._append.call_args_list}
    assert "Save or replace" in labels[tray._SAVE_CREDENTIALS]
    assert "Delete" in labels[tray._DELETE_CREDENTIALS]
    dialog.manage.assert_called_once_with(19, delete=delete)
    window._destroy_menu.assert_called_once_with(123)
