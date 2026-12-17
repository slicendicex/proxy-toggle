import ctypes as ct
import gc
import json
import os
import subprocess
import sys
import traceback
import weakref
from ctypes import wintypes as w
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from proxy_toggle.ui.preferences import PreferenceStore
from proxy_toggle.ui.session import GuiPreferences


def test_preferences_round_trip_persists_only_allowed_fields(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    store = PreferenceStore(path)
    assert store.load() == GuiPreferences()
    for interval, seconds in (
        ("30 seconds", 30),
        ("1 minute", 60),
        ("5 minutes", 300),
        ("15 minutes", 900),
    ):
        selected = GuiPreferences("light", True, interval, True)
        store.save(selected)
        assert json.loads(path.read_text()) == {
            "theme": "light",
            "auto_checks": True,
            "interval_seconds": seconds,
        }
        assert store.load() == GuiPreferences("light", True, interval)
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize(
    "data",
    [
        b"not JSON",
        b"[]",
        b'{"theme":"System","auto_checks":"true","interval_seconds":1}',
        b"\xff",
        b" " * 17000,
        b'{"auto_checks":1,"interval_seconds":60.0}',
    ],
)
def test_invalid_settings_safe_defaults(tmp_path, data):
    path = tmp_path / "settings.json"
    path.write_bytes(data)
    assert PreferenceStore(path).load() == GuiPreferences()


def test_failed_replace_keeps_prior_preferences(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    store = PreferenceStore(path)
    store.save(GuiPreferences())
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError))
    with pytest.raises(PermissionError):
        store.save(GuiPreferences("light", True))
    assert store.load() == GuiPreferences()
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows GUI bindings")
@pytest.mark.parametrize(
    "scenario", ["settings", "settings-and-exit", "exit", "error", "chained-error"]
)
def test_native_tk_shutdown(tmp_path, scenario):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "faulthandler",
            "-c",
            "import runpy, sys; from pathlib import Path; "
            "runpy.run_path(sys.argv[1])['_check_native_shutdown'](sys.argv[2], Path(sys.argv[3]))",
            str(Path(__file__).resolve()),
            scenario,
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, (
        f"Exit code {result.returncode:#010x}\n{result.stdout}\n{result.stderr}"
    )
    assert "TtkMonitorWindow: 0 before finalization" in result.stdout


def _monitor_windows():
    user = ct.WinDLL("user32")
    kernel = ct.WinDLL("kernel32")
    kernel.GetCurrentThreadId.restype = w.DWORD
    callback = ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumThreadWindows.argtypes = (w.DWORD, callback, w.LPARAM)
    user.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, ct.c_int)
    monitors = []

    @callback
    def visit(hwnd, _):
        name = ct.create_unicode_buffer(64)
        user.GetClassNameW(hwnd, name, len(name))
        if name.value == "TtkMonitorClass":
            monitors.append(hwnd)
        return True

    user.EnumThreadWindows(kernel.GetCurrentThreadId(), visit, 0)
    return monitors


def _exercise_preference_failure(ui, store, monkeypatch):
    from proxy_toggle.ui.popup import TrayPopup

    def restarted():
        restored = TrayPopup.__new__(TrayPopup)
        restored.preferences = PreferenceStore(store.path).load()
        restored.services = ui.services
        restored.root = Mock()
        restored.check_timer = None
        restored.schedule_checks()
        return restored

    ui.show((490, 510), interactive=False)
    ui.schedule_checks()
    assert ui.check_timer is not None
    ui.open_panel("settings")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", Mock(side_effect=PermissionError))
        ui.detail.automatic_switch.toggle()
        assert not ui.preferences.auto_checks and ui.check_timer is None
        resumed = restarted()
        resumed.root.after.assert_called_once_with(60000, resumed.auto_check)
        assert "may resume after restart" in ui.detail.preference_message.cget("text")
    ui.close_panel()
    ui.open_panel("settings")
    assert not ui.detail.automatic_switch.get()
    retry = next(
        control
        for control in ui.detail.controls
        if control.cget("text") == "Retry save"
    )
    retry.invoke()
    restarted().root.after.assert_not_called()
    assert ui.detail.preference_message.cget("text") == ""
    assert ui.check_timer is None
    return weakref.ref(retry)


def _close_standalone_settings(store, monkeypatch):
    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.session import ConnectionView
    from proxy_toggle.ui.windows import HiddenRoot

    root = HiddenRoot()
    root.withdraw()
    services = Mock()
    services.connection.return_value = ConnectionView(True, "unchecked", "Not checked")
    services.checking = False
    ui = TrayPopup(root, store.load(), services, Mock(), preview=False, store=store)
    try:
        assert len(_monitor_windows()) == 1
        retry = _exercise_preference_failure(ui, store, monkeypatch)
        services.cancel_automatic_check.assert_called_once()
        return weakref.ref(root), retry
    finally:
        ui.close()
        root.destroy()
        assert not root.tk.splitlist(root.tk.call("after", "info"))


def _run_until_exit(store, monkeypatch, scenario):
    from proxy_toggle.core.proxy import ProxyState
    from proxy_toggle.ui import application
    from proxy_toggle.windows import tray
    from proxy_toggle.windows.gui_tray import GuiTray
    from proxy_toggle.windows.startup import StartupState

    class LoopError(RuntimeError):
        pass

    def fail_theme(root):
        raise OSError("GUI cause fixture")

    def fail_mainloop(root):
        if scenario == "error":
            raise LoopError("GUI loop fixture")
        try:
            fail_theme(root)
        except OSError as error:
            raise LoopError("GUI loop fixture") from error

    class Adapter:
        def read_state(self):
            return ProxyState(True, "proxy.invalid:8080", "", "", False, False)

    class TestTray(GuiTray):
        def __init__(self, show):
            super().__init__(show)
            self._notify = lambda *_: True

    startup = Mock()
    startup.read.return_value = StartupState(False, False, False)
    monkeypatch.setattr(tray, "_MUTEX", f"{tray._MUTEX}.TkShutdown.{os.getpid()}")
    monkeypatch.setattr(application, "GuiTray", TestTray)
    monkeypatch.setattr(application, "WinInetProxyAdapter", Adapter)
    monkeypatch.setattr(application, "StartupRegistration", lambda: startup)
    monkeypatch.setattr(application, "local_preferences", lambda: store)

    refs = []
    original_run = application.GuiApplication.run

    def run(app):
        assert len(_monitor_windows()) == 1
        refs.extend((weakref.ref(app), weakref.ref(app.root)))
        if scenario in ("error", "chained-error"):
            app.popup.open_panel("settings")
            original_run(app)
            raise AssertionError("Expected GUI loop error")
        errors = []

        def exit_from_menu():
            open_settings = scenario == "settings-and-exit"
            if open_settings and app.services.connection().enabled is None:
                app.root.after(10, exit_from_menu)
                return
            try:
                if open_settings:
                    refs.append(
                        _exercise_preference_failure(app.popup, store, monkeypatch)
                    )
                    app.popup.close_panel()
                else:
                    app.popup.show((490, 510), interactive=False)
            except Exception as error:
                errors.append(error)
            finally:
                app.popup.actions["exit"].invoke()

        app.root.after(0, exit_from_menu)
        original_run(app)
        assert app.exiting
        if errors:
            raise errors.pop()

    monkeypatch.setattr(application.GuiApplication, "run", run)
    if scenario in ("error", "chained-error"):
        monkeypatch.setattr(application.HiddenRoot, "mainloop", fail_mainloop)
        try:
            application.run_gui()
        except LoopError as error:
            assert str(error) == "GUI loop fixture"
            assert traceback.extract_tb(error.__traceback__)[-1].name == "fail_mainloop"
            if scenario == "chained-error":
                assert isinstance(error.__cause__, OSError)
                assert (
                    traceback.extract_tb(error.__cause__.__traceback__)[-1].name
                    == "fail_theme"
                )
            assert not _monitor_windows(), "TtkMonitorWindow retained by exception"
            assert all(ref() is None for ref in refs), "Tk owners retained by exception"
        else:
            raise AssertionError("The GUI loop error did not propagate")
    else:
        assert application.run_gui()
    return refs


def _check_native_shutdown(scenario, directory):
    store = PreferenceStore(directory / "settings.json")
    store.save(GuiPreferences(auto_checks=True))
    # Make the shutdown assertion independent of incidental automatic GC.
    gc.disable()
    try:
        assert not _monitor_windows()
        with pytest.MonkeyPatch.context() as monkeypatch:
            if scenario == "settings":
                refs = _close_standalone_settings(store, monkeypatch)
                # The test itself owns widgets until its helper returns.
                gc.collect()
            else:
                refs = _run_until_exit(store, monkeypatch, scenario)
            assert not _monitor_windows(), (
                "TtkMonitorWindow still present after shutdown"
            )
            assert all(ref() is None for ref in refs), "Tk owners still reachable"
        print("TtkMonitorWindow: 0 before finalization", flush=True)
    finally:
        gc.collect()


def test_startup_switch_uses_gui_and_duplicate_is_silent(monkeypatch, capsys):
    from proxy_toggle import __main__ as entry

    application = ModuleType("proxy_toggle.ui.application")
    application.run_gui = Mock(return_value=False)
    monkeypatch.setitem(sys.modules, application.__name__, application)
    assert entry.main(["--startup"]) == 0
    application.run_gui.assert_called_once_with(preview=False)
    assert not capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry API")
def test_startup_registration_and_external_changes():
    from proxy_toggle.windows.startup import APPROVAL, NAME, RUN, StartupRegistration

    class Registry:
        HKEY_CURRENT_USER = 1
        KEY_QUERY_VALUE, KEY_SET_VALUE, KEY_WOW64_64KEY = 1, 2, 256
        REG_SZ, REG_BINARY = 1, 3

        def __init__(self):
            self.keys = {RUN: {"Unrelated": ("keep", self.REG_SZ)}, APPROVAL: {}}
            self.fail_write = False

        def OpenKey(self, hive, path, reserved, access):
            assert hive == self.HKEY_CURRENT_USER and access & self.KEY_WOW64_64KEY
            return _Key(path)

        CreateKeyEx = OpenKey

        def QueryValueEx(self, key, name):
            try:
                return self.keys[key][name]
            except KeyError:
                raise FileNotFoundError from None

        def SetValueEx(self, key, name, reserved, kind, value):
            assert key == RUN and name == NAME
            if self.fail_write:
                raise PermissionError
            self.keys[key][name] = value, kind

        def DeleteValue(self, key, name):
            assert key == RUN and name == NAME
            try:
                del self.keys[key][name]
            except KeyError:
                raise FileNotFoundError from None

    class _Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self.path

        def __exit__(self, *args):
            pass

    registry = Registry()
    command = Mock(return_value=r'"C:\Portable Folder\ProxyToggle.exe" --startup')
    ctrl = StartupRegistration(registry, command)
    off = ctrl.read()
    assert not off.registered and off.can_enable
    registry.fail_write = True
    failure = ctrl.set_enabled(True, off)
    assert not failure.active and "Could not update" in failure.message
    registry.fail_write = False
    on = ctrl.set_enabled(True, failure)
    assert on.active and registry.keys[RUN][NAME] == (
        command.return_value,
        registry.REG_SZ,
    )
    registry.keys[APPROVAL][NAME] = (b"\x03" + bytes(11), registry.REG_BINARY)
    disabled = ctrl.read()
    assert disabled.registered and not disabled.active and not disabled.can_enable
    assert ctrl.set_enabled(True, on) == disabled
    assert registry.keys[APPROVAL][NAME][0][0] == 3
    assert not ctrl.set_enabled(False, disabled).registered
    assert set(registry.keys[RUN]) == {"Unrelated"}
    del registry.keys[APPROVAL][NAME]
    on = ctrl.set_enabled(True, ctrl.read())
    command.return_value = r'"D:\New Folder\ProxyToggle.exe" --startup'
    stale = ctrl.read()
    assert stale.registered and not stale.active and stale.can_enable
    assert ctrl.set_enabled(True, stale).active
    registry.keys[APPROVAL][NAME] = (b"unknown", registry.REG_BINARY)
    assert not ctrl.read().can_enable
    assert not ctrl.read().active


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable paths")
def test_portable_startup_path_and_gui_subsystem(tmp_path, monkeypatch):
    from proxy_toggle.windows import startup

    monkeypatch.setattr(startup, "gettempdir", lambda: str(tmp_path / "Temp"))
    portable = tmp_path / "Portable Folder" / "ProxyToggle.exe"
    portable.parent.mkdir()
    head = bytearray(64 + 94)
    head[:2], head[60:64] = b"MZ", (64).to_bytes(4, "little")
    head[64:68], head[88:90], head[156:158] = b"PE\0\0", b"\x0b\x02", b"\x02\0"
    portable.write_bytes(head)
    runtime = SimpleNamespace(
        frozen=True,
        executable=str(portable),
        _MEIPASS=str(tmp_path / "Temp" / "_MEI123"),
    )
    assert startup.portable_command(runtime) == f'"{portable.resolve()}" --startup'
    runtime.frozen = False
    assert startup.portable_command(runtime) is None
    runtime.frozen = True
    runtime._MEIPASS = str(portable.parent)
    assert startup.portable_command(runtime) is None
    runtime._MEIPASS = None
    head[156] = 3
    portable.write_bytes(head)
    assert startup.portable_command(runtime) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI bindings")
def test_scheduler_uses_one_timer_and_stops_on_proxy_off_or_close():
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from proxy_toggle.ui.popup import TrayPopup

    popup = TrayPopup.__new__(TrayPopup)
    popup.preview = False
    popup.preferences = GuiPreferences()
    popup.services = Mock()
    popup.services.connection.return_value.enabled = True
    popup.root = Mock()
    popup.root.after.side_effect = ("check1", "check2", "check3")
    popup.action = Mock()
    popup.check_timer = None
    popup.schedule_checks()
    popup.root.after.assert_not_called()
    popup.preferences.auto_checks = True
    popup.schedule_checks()
    popup.schedule_checks(reset=False)
    popup.root.after.assert_called_once_with(60000, popup.auto_check)
    popup.preferences.interval = "30 seconds"
    popup.schedule_checks()
    popup.root.after_cancel.assert_called_once_with("check1")
    popup.root.after.assert_called_with(30000, popup.auto_check)
    popup.auto_check()
    popup.action.assert_called_once_with("automatic_check")
    popup.services.connection.return_value.enabled = False
    popup.schedule_checks(reset=False)
    assert popup.check_timer is None
    popup.root.after_cancel.assert_called_with("check3")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI bindings")
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_interval_choices_leave_settings_layout_intact(tmp_path, theme):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.session import ConnectionView
    from proxy_toggle.ui.windows import HiddenRoot

    store = PreferenceStore(tmp_path / "preferences.json")
    services = Mock()
    services.connection.return_value = ConnectionView(True, "unchecked", "Not checked")
    root = HiddenRoot()
    root.withdraw()
    popup = TrayPopup(
        root, GuiPreferences(theme, True), services, Mock(), preview=False, store=store
    )
    try:
        popup.show((490, 510), interactive=False)
        popup.open_panel("settings")
        root.update()
        panel = popup.detail
        panel.fit = Mock(wraps=panel.fit)
        selector = panel.interval_selector
        controls = panel.controls.copy()
        timer = popup.check_timer
        selector.invoke()
        root.update()
        assert all(button.winfo_ismapped() for button in panel.choice_buttons)
        panel.fit.assert_not_called()
        panel.index = panel.controls.index(selector)
        panel.focus_step(1)
        panel.choice_buttons[0].invoke()
        root.update()
        assert popup.detail is panel and panel.controls == controls
        assert panel.controls[panel.index] is selector
        assert selector.cget("text").startswith("30 seconds")
        assert store.load() == GuiPreferences(theme, True, "30 seconds")
        assert popup.check_timer and popup.check_timer != timer

        timer = popup.check_timer
        selector.invoke()
        panel.choice_buttons[0].invoke()
        assert popup.check_timer == timer
        selector.invoke()
        panel.escape(None)
        assert panel.choices is None and popup.detail is panel
        selector.invoke()
        panel.automatic_switch.toggle()
        root.update()
        assert panel.choices is None and selector.cget("state") == "disabled"
        assert not store.load().auto_checks and popup.check_timer is None
        panel.fit.assert_not_called()
    finally:
        popup.close()
        for job in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(job)
        root.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI bindings")
def test_tk_settings_persist_and_reflect_startup_and_about(tmp_path):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from importlib.metadata import version

    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.windows import HiddenRoot
    from proxy_toggle.windows.startup import StartupState

    store = PreferenceStore(tmp_path / "preferences.json")
    registration = Mock()
    off = StartupState(False, False, True)
    on = StartupState(True, True, True)
    registration.read.return_value = off
    registration.set_enabled.return_value = on
    services = Mock()
    from proxy_toggle.ui.session import ConnectionView

    services.connection.return_value = ConnectionView(True, "unchecked", "Not checked")
    root = HiddenRoot()
    root.withdraw()
    popup = TrayPopup(
        root,
        store.load(),
        services,
        Mock(),
        preview=False,
        store=store,
        startup=registration,
    )
    try:
        popup.show((490, 510), interactive=False)
        popup.open_panel("settings")
        popup.detail.startup_switch.toggle()
        registration.set_enabled.assert_called_once_with(True, off)
        assert popup.detail.startup_switch.get()
        registration.read.return_value = StartupState(
            True, False, False, "Disabled in Windows"
        )
        popup.refresh_startup()
        assert not popup.detail.startup_switch.get()
        assert popup.detail.startup_switch.cget("state") == "disabled"
        popup.detail.automatic_switch.toggle()
        assert popup.check_timer is not None and store.load().auto_checks
        popup.change_theme("light")
        assert store.load().theme == "light"
        popup.open_panel("about")
        labels = [
            widget.cget("text")
            for widget in popup.detail.frame.winfo_children()
            if isinstance(widget, pytest.importorskip("customtkinter").CTkLabel)
        ]
        assert f"Version v{version('proxy-toggle')}" in labels
    finally:
        popup.close()
        assert popup.check_timer is None
        for job in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(job)
        root.destroy()
