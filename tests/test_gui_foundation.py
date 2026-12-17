import ctypes as ct
import sys
from ctypes import wintypes as w
from threading import get_ident
from unittest.mock import Mock

import pytest

from proxy_toggle.ui.design import ASSETS, ICONS, PALETTES, icon_path
from proxy_toggle.ui.preview import PreviewServices
from proxy_toggle.windows import tray as native

windows = pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows")


@windows
@pytest.mark.parametrize("stage", ["show", "refit"])
def test_popup_recovers_after_positioning_failure(monkeypatch, stage):
    pytest.importorskip("customtkinter")
    from proxy_toggle.ui import popup
    from proxy_toggle.ui.session import GuiPreferences
    from proxy_toggle.ui.windows import HiddenRoot

    root = HiddenRoot()
    root.withdraw()
    ui = popup.TrayPopup(
        root, GuiPreferences(), PreviewServices(), Mock(), preview=True
    )
    anchor = (490, 510)
    operation = popup.set_pos
    if stage == "refit":
        ui.tray_click(anchor, interactive=False)
        ui.cancel_refit()
    fail = Mock(return_value=0)

    try:
        monkeypatch.setattr(popup, "set_pos", fail)
        with pytest.raises(RuntimeError, match="SetWindowPos"):
            if stage == "refit":
                ui.refit()
            else:
                ui.tray_click(anchor, interactive=False)
        assert not ui.popup_open and ui.placement is None
        assert ui.focus_job is None and ui.fit_job is None
        assert ui.host.state() == "withdrawn"
        monkeypatch.setattr(popup, "set_pos", operation)
        ui.refresh_layout()
        ui.tray_click(anchor, interactive=False)
        assert ui.popup_open and ui.host.state() != "withdrawn"
    finally:
        ui.close()
        root.destroy()


@windows
@pytest.mark.parametrize("scale", [1, 1.25, 1.5, 2])
def test_popup_cards_share_a_solid_rectangular_surface(monkeypatch, scale):
    ctk = pytest.importorskip("customtkinter")
    from customtkinter.windows.widgets.scaling import ScalingTracker

    from proxy_toggle.ui import windows as ui_windows
    from proxy_toggle.ui.design import INSET
    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.session import GuiPreferences
    from proxy_toggle.ui.windows import FramelessWindow, HiddenRoot
    from proxy_toggle.windows import geometry

    get_region_box = geometry.bind(
        geometry.user, "GetWindowRgnBox", ct.c_int, w.HWND, ct.POINTER(w.RECT)
    )
    visible = geometry.bind(geometry.user, "IsWindowVisible", w.BOOL, w.HWND)
    get_dwm_attribute = geometry.bind(
        geometry.dwm,
        "DwmGetWindowAttribute",
        ct.c_long,
        w.HWND,
        w.DWORD,
        ct.c_void_p,
        w.DWORD,
    )
    reveal = FramelessWindow.deiconify
    repaint = ui_windows.repaint_window
    prepared_bounds = {}
    outgoing = None

    def check_reveal(host):
        hwnd = geometry.get_ancestor(host.winfo_id(), 2)
        assert not visible(hwnd)
        prepared_bounds[hwnd] = geometry.bounds(hwnd)
        return reveal(host)

    monkeypatch.setattr(FramelessWindow, "deiconify", check_reveal)

    def check_repaint(hwnd):
        cloaked = w.DWORD()
        assert get_dwm_attribute(hwnd, 14, ct.byref(cloaked), ct.sizeof(cloaked)) == 0
        assert cloaked.value & 1
        if outgoing:
            assert visible(outgoing)
        repaint(hwnd)

    monkeypatch.setattr(ui_windows, "repaint_window", check_repaint)
    root = HiddenRoot()
    root.withdraw()
    previous_scale = ScalingTracker.widget_scaling
    ctk.set_widget_scaling(scale / ScalingTracker.get_window_dpi_scaling(root))
    ui = TrayPopup(root, GuiPreferences(), PreviewServices(), Mock(), preview=True)

    def inspect(popup, palette):
        root.update()
        assert visible(popup.hwnd)
        assert geometry.bounds(popup.hwnd) == prepared_bounds[popup.hwnd]
        card = popup.card
        background = palette["bg"]
        assert not popup.host.wm_attributes("-transparentcolor")
        assert popup.host.cget("fg_color") == background
        assert card.cget("background") == background
        assert card.cget("highlightthickness") == 0
        assert card.viewport.cget("fg_color") == background
        assert card.canvas.cget("background") == background
        assert card.content.cget("fg_color") == background
        assert card.viewport.winfo_x() == int(INSET * scale)
        assert get_region_box(popup.hwnd, ct.byref(w.RECT())) == 0

    try:
        for theme, palette in PALETTES.items():
            ui.preferences.theme = theme
            ui.sync()
            ui.show((800, 650), interactive=False)
            inspect(ui, palette)
            outgoing = ui.hwnd
            for name in ("settings", "about", "licenses", "windows_proxy"):
                ui.open_panel(name)
                inspect(ui.detail, palette)
                if name == "about":
                    assert [
                        (button.cget("text"), button.cget("image"))
                        for button in ui.detail.controls
                        if button.cget("image") is not None
                    ] == [
                        ("Source code", ui.images[theme, "globe"]),
                        ("Report an issue", ui.images[theme, "bug"]),
                        ("Releases", ui.images[theme, "package"]),
                        ("Third-party licenses", ui.images[theme, "file-text"]),
                    ]
                assert not visible(outgoing)
                outgoing = ui.detail.hwnd
            ui.close_panel()
            inspect(ui, palette)
            assert not visible(outgoing)
            outgoing = None
            ui.hide()
    finally:
        ui.close()
        root.destroy()
        ctk.set_widget_scaling(previous_scale)


@windows
@pytest.mark.parametrize("scale", [1.25, 1.5, 2])
def test_exit_accepts_native_hit_after_rescale_and_scroll(monkeypatch, scale):
    ctk = pytest.importorskip("customtkinter")
    from customtkinter.windows.widgets.scaling import ScalingTracker

    from proxy_toggle.ui import popup
    from proxy_toggle.ui.session import GuiPreferences
    from proxy_toggle.ui.windows import HiddenRoot
    from proxy_toggle.windows import geometry

    window_at = geometry.bind(geometry.user, "WindowFromPoint", w.HWND, w.POINT)
    root = HiddenRoot()
    root.withdraw()
    ui = popup.TrayPopup(
        root, GuiPreferences(theme="dark"), PreviewServices(), Mock(), preview=True
    )
    initial_scale = ScalingTracker.widget_scaling
    _, area = geometry.monitor_work_area((0, 0))
    anchor = (area.left + 500, area.top + 200)
    short_area = w.RECT(area.left, area.top, area.right, area.top + 210)
    monkeypatch.setattr(popup, "foreground_window", lambda: ui.hwnd)

    def assert_exit_is_clickable():
        ui.canvas.yview_moveto(1)
        root.update_idletasks()
        exit_button = ui.actions["exit"]
        x = exit_button.winfo_rootx() + exit_button.winfo_width() // 2
        y = exit_button.winfo_rooty() + exit_button.winfo_height() // 2
        assert geometry.get_ancestor(window_at(w.POINT(x, y)), 2) == ui.hwnd
        hit = ui.host.winfo_containing(x, y)
        assert hit is exit_button or hit.master is exit_button
        left, top, right, bottom = geometry.bounds(ui.hwnd)
        assert bottom - top == ui.host.winfo_height() == 210
        assert ui.canvas.winfo_height() + 2 * ui.card.viewport.winfo_y() == 210

    try:
        ui.show(anchor, interactive=False)
        root.update()
        ctk.set_widget_scaling(scale / ScalingTracker.get_window_dpi_scaling(ui.host))
        ui.change_theme("light")
        ui.close_panel()
        ui.hide()
        monkeypatch.setattr(
            popup, "monitor_work_area", lambda _: (w.POINT(*anchor), short_area)
        )
        ui.show(anchor, interactive=False)
        root.update()
        assert_exit_is_clickable()
        root.after(200, root.quit)
        root.mainloop()
        assert_exit_is_clickable()
    finally:
        ui.close()
        root.destroy()
        ctk.set_widget_scaling(initial_scale)


@windows
@pytest.mark.parametrize("failed_cloak", [True, False])
def test_popup_navigation_survives_dwm_failure(monkeypatch, failed_cloak):
    pytest.importorskip("customtkinter")
    from proxy_toggle.ui import windows as ui_windows
    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.session import GuiPreferences
    from proxy_toggle.windows import geometry

    get_dwm = geometry.bind(
        geometry.dwm,
        "DwmGetWindowAttribute",
        ct.c_long,
        w.HWND,
        w.DWORD,
        ct.c_void_p,
        w.DWORD,
    )
    visible = geometry.bind(geometry.user, "IsWindowVisible", w.BOOL, w.HWND)
    cloak = ui_windows.cloak_window
    failure = Mock()

    def fail(hwnd, cloaked):
        if cloaked is failed_cloak:
            failure(cloaked)
            raise OSError("DwmSetWindowAttribute failed (HRESULT 0x80070057).")
        cloak(hwnd, cloaked)

    def assert_visible(hwnd):
        value = w.DWORD()
        assert visible(hwnd)
        assert get_dwm(hwnd, 14, ct.byref(value), ct.sizeof(value)) == 0
        assert value.value == 0

    root = ui_windows.HiddenRoot()
    root.withdraw()
    ui = TrayPopup(root, GuiPreferences(), PreviewServices(), Mock(), preview=True)
    try:
        monkeypatch.setattr(ui_windows, "cloak_window", fail)
        ui.show((800, 650), interactive=True)
        assert_visible(ui.hwnd)
        failure.assert_called_once_with(failed_cloak)
        monkeypatch.setattr(ui_windows, "cloak_window", cloak)
        ui.open_panel("settings")
        settings_hwnd = ui.detail.hwnd
        assert_visible(settings_hwnd)
        # Exercise failure independently on the reused main window.
        ui.host._use_cloak = True
        failure.reset_mock()
        monkeypatch.setattr(ui_windows, "cloak_window", fail)
        if not failed_cloak:
            with monkeypatch.context() as patch:
                patch.setattr(
                    ui.host,
                    "_replace_cloaked_wrapper",
                    Mock(side_effect=OSError("Recovery unavailable")),
                )
                with pytest.raises(OSError, match="Recovery unavailable"):
                    ui.close_panel()
            assert ui.panel_name == "settings"
            assert_visible(settings_hwnd)
        ui.close_panel()
        assert_visible(ui.hwnd)
        assert ui.detail is None and not visible(settings_hwnd)
        failure.assert_called_once_with(failed_cloak)
    finally:
        ui.close()
        root.destroy()


@windows
def test_queued_navigation_cannot_interrupt_active_paint(monkeypatch):
    pytest.importorskip("customtkinter")
    from proxy_toggle.ui import windows as ui_windows
    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.session import GuiPreferences

    root = ui_windows.HiddenRoot()
    root.withdraw()
    ui = TrayPopup(root, GuiPreferences(), PreviewServices(), Mock(), preview=True)
    repaint = ui_windows.repaint_window
    attempted = Mock()

    def open_about(_):
        attempted()
        ui.open_panel("about")

    def queue_navigation(hwnd):
        ui.host.event_generate("<<OpenAbout>>", when="tail")
        repaint(hwnd)

    try:
        ui.show((800, 650), interactive=True)
        root.update()
        ui.host.bind("<<OpenAbout>>", open_about)
        monkeypatch.setattr(ui_windows, "repaint_window", queue_navigation)
        ui.open_panel("settings")
        attempted.assert_called_once()
        assert ui.panel_name == "settings" and not ui.presenting
        monkeypatch.setattr(ui_windows, "repaint_window", repaint)
        ui.open_panel("about")
        assert ui.panel_name == "about"
    finally:
        ui.close()
        root.destroy()


def test_preview_reachability_resets_with_proxy_state():
    services = PreviewServices()
    assert services.connection().icon == "unchecked"
    services.check_connection()
    assert services.connection().status == "Reachable"
    assert services.connection().response_time == "233 ms"
    services.request_proxy_enabled(False, 0)
    assert services.connection().icon == "off"
    services.check_connection()
    assert services.connection().icon == "off"
    services.request_proxy_enabled(True, 0)
    assert services.connection().icon == "unchecked"
    assert services.connection().last_check == "—"


def test_gui_entry_does_not_construct_native_services(monkeypatch):
    from types import ModuleType

    from proxy_toggle import __main__ as entry

    application = ModuleType("proxy_toggle.ui.application")
    application.run_gui = Mock(return_value=True)
    monkeypatch.setitem(sys.modules, application.__name__, application)
    forbidden = Mock(side_effect=AssertionError("Live service constructed"))
    for name in (
        "WinInetProxyAdapter",
        "TrayWindow",
    ):
        monkeypatch.setattr(entry, name, forbidden)
    assert entry.main(["--preview-gui"]) == 0
    application.run_gui.assert_called_once_with(preview=True)
    forbidden.assert_not_called()


def test_packaged_icon_sources_palettes_and_sizes():
    for theme in PALETTES:
        for name in ICONS:
            assert (ASSETS / "lucide" / f"{name}.svg").is_file()
            assert icon_path(theme, name).is_file()
        for state in ("connected", "unchecked", "warning", "error", "off"):
            path = ASSETS / "tray" / theme / state
            ico = path.with_suffix(".ico").read_bytes()
            assert path.with_suffix(".svg").is_file()
            assert ico[:6] == b"\x00\x00\x01\x00\x07\x00"
            assert {
                (ico[6 + i * 16] or 256, ico[7 + i * 16] or 256) for i in range(7)
            } == {(size, size) for size in (16, 20, 24, 32, 48, 64, 256)}
    assert (ASSETS / "lucide" / "LICENSE").is_file()


@windows
def test_shell_activation_queue_icon_palettes_and_restart(monkeypatch):
    from proxy_toggle.windows import gui_tray

    window = gui_tray.GuiTray(Mock())
    window._anchor = Mock(return_value=(101, 102))
    window._message_time = Mock(return_value=100)
    for event in (
        gui_tray._SELECT,
        gui_tray._LEFT_UP,
        gui_tray._CONTEXT,
        gui_tray._KEYSELECT,
    ):
        window._handle(None, native._TRAY_EVENT, 77 | (-2 & 0xFFFF) << 16, event)
    assert window._anchor.call_count == 0
    assert window.next_event() == ("activate", (77, -2))
    assert window.next_event() == ("activate", (77, -2))
    assert window.next_event() == ("activate", (101, 102))
    assert window.next_event() is None

    palette = Mock(return_value="light")
    monkeypatch.setattr(gui_tray, "taskbar_palette", palette)
    window._find = Mock(return_value=123)
    window._dpi = Mock(return_value=144)
    window._metric = Mock(return_value=24)
    window._load = Mock(side_effect=(11, 12, 13))
    window._destroy_icon = Mock(return_value=True)
    window._notify = Mock(return_value=True)
    window.show_status("connected", "Review")
    assert [args.args[0] for args in window._notify.call_args_list] == [0, 4]
    assert window._load.call_args.args[1].endswith(r"light\connected.ico")
    assert window._load.call_args.args[3:5] == (24, 24)
    window.show_status("connected", "Review")
    window._load.assert_called_once()
    palette.return_value = "dark"
    window.show_status("connected", "Review")
    assert window._load.call_args.args[1].endswith(r"dark\connected.ico")
    window._destroy_icon.assert_called_once_with(11)

    window._handle(None, window._taskbar_created, 0, 0)
    assert window._visible
    assert window.next_event() == ("restart", None)
    window.show_status("error", "Review")
    assert window._load.call_args.args[1].endswith(r"dark\error.ico")
    assert [call.args[0] for call in window._notify.call_args_list][-2:] == [0, 4]

    window._notify.reset_mock()
    window._notify.side_effect = lambda operation, _data: operation != 1
    window._handle(None, native._WM_TIMER, native._TIMER, 0)
    assert window.next_event() == ("refresh", None)
    window.show_status("error", "Review")
    assert [call.args[0] for call in window._notify.call_args_list] == [1, 0, 4]
    window._finish()
    assert [call.args[0] for call in window._destroy_icon.call_args_list] == [
        11,
        12,
        13,
    ]


@windows
def test_gui_shares_existing_single_instance_protection(monkeypatch):
    from proxy_toggle.windows.gui_tray import GuiTray

    monkeypatch.setattr(native, "_MUTEX", native._MUTEX + ".GuiTest")
    show = Mock()
    window = GuiTray(show)
    handle = window._create_mutex(None, False, native._MUTEX)
    assert handle and ct.get_last_error() != 183
    try:
        assert window.run() is False
        show.assert_not_called()
    finally:
        assert window._close_handle(handle)


@windows
def test_tk_components_focus_drag_overflow_and_tray_reentry(monkeypatch, caplog):
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from proxy_toggle.ui import drag, popup
    from proxy_toggle.ui.application import GuiApplication
    from proxy_toggle.ui.windows import HiddenRoot
    from proxy_toggle.windows.geometry import bounds, monitor_work_area
    from proxy_toggle.windows.gui_tray import GuiTray

    monkeypatch.setattr(native, "_MUTEX", native._MUTEX + ".GuiLiveTest")
    calls = []
    errors = []
    _, area = monitor_work_area((0, 0))
    anchor = (area.left + 490, area.top + 510)
    packed = (anchor[0] & 0xFFFF) | (anchor[1] & 0xFFFF) << 16
    owner = get_ident()
    services = PreviewServices()

    def run(window):
        root = HiddenRoot()
        root.withdraw()
        app = GuiApplication(window, services, root)
        ui = app.popup
        original = ui.tray_click
        failed_once = False

        def activate(*args, **kwargs):
            nonlocal failed_once
            assert get_ident() == owner
            if not failed_once:
                failed_once = True
                raise RuntimeError("test redaction value")
            calls.append(args[0])
            original(*args, **kwargs)

        monkeypatch.setattr(ui, "tray_click", activate)
        monkeypatch.setattr(popup, "foreground_window", lambda: ui.hwnd)

        def click(text):
            next(
                control
                for control in ui.detail.controls
                if hasattr(control, "invoke") and control.cget("text") == text
            ).invoke()

        def prepare():
            assert not ui.popup_open
            ui.show(anchor, interactive=False)
            root.update()
            left, top, right, bottom = bounds(ui.hwnd)
            assert (right - left, bottom - top) == (
                ui.panel.winfo_reqwidth() + 2 * ui.card.viewport.winfo_x(),
                ui.panel.winfo_reqheight() + 2 * ui.card.viewport.winfo_y(),
            )
            hit = ui.host.winfo_containing(
                ui.panel.winfo_rootx() + ui.panel.winfo_width() * 2 // 3,
                ui.panel.winfo_rooty() + 8,
            )
            assert hit is ui.header or hit.master is ui.header
            top_band = ui.host.winfo_containing((left + right) // 2, top + 4)
            assert top_band is ui.card
            for surface in (hit, top_band):
                left, top, _, _ = bounds(ui.hwnd)
                cursor = Mock(
                    side_effect=[(left + 100, top + 4), (left + 115, top + 19)]
                )
                monkeypatch.setattr(drag, "cursor_position", cursor)
                surface.event_generate("<ButtonPress-1>", x=5, y=4)
                surface.event_generate("<B1-Motion>", x=20, y=19)
                surface.event_generate("<ButtonRelease-1>", x=20, y=19)
                assert bounds(ui.hwnd)[:2] == [left + 15, top + 15]

            assert "authentication" not in ui.actions
            assert ui.status.cget("text") == "Proxy enabled"
            assert [label.cget("text") for label, _ in ui.facts] == [
                "Connection",
                "Response time",
                "Last check",
            ]
            assert ui.mark.cget("image") is ui.images["dark", "unchecked"]
            with monkeypatch.context() as patch:
                assert_unchanged = Mock()
                for widget in (
                    ui.status,
                    ui.dot,
                    ui.mark,
                    *ui.buttons,
                    *(label for pair in ui.facts for label in pair),
                ):
                    patch.setattr(widget, "configure", assert_unchanged)
                ui.sync_status()
                assert_unchanged.assert_not_called()
            app.action("diagnostics")
            assert ui.facts[0][1].cget("text") == "Reachable"
            assert ui.mark.cget("image") is ui.images["dark", "connected"]
            ui.open_panel("about")
            about = ui.detail
            ui.open_panel("about")
            assert ui.detail is about
            left, top, _, _ = bounds(about.hwnd)
            monkeypatch.setattr(
                drag,
                "cursor_position",
                Mock(side_effect=[(left + 60, top + 15), (left + 75, top + 30)]),
            )
            about.drag.start(None)
            about.drag.move(None)
            about.drag.release(None)
            assert bounds(about.hwnd)[:2] == [left + 15, top + 15]
            click("Source code")
            click("Close")
            ui.open_panel("settings")
            assert not ui.detail.startup_switch.get()
            assert ui.detail.interval_selector.cget("state") == "disabled"
            ui.detail.startup_switch.toggle()
            ui.change_theme("light")
            assert ui.detail.startup_switch.get()
            ui.detail.automatic_switch.toggle()
            ui.detail.interval_selector.invoke()
            click("30 seconds")
            assert ui.preferences.interval == "30 seconds"
            ui.detail.interval_selector.invoke()
            assert ui.detail.choices is not None
            ui.detail.placement = (
                ui.detail.placement[0],
                w.RECT(area.left, area.top, area.right, area.top + 220),
            )
            ui.detail.fit(*ui.detail.placement)
            assert ui.detail.canvas.yview()[1] < 1
            ui.detail.focus_step(-1)
            assert ui.detail.canvas.yview()[0] > 0

            for i in range(48):
                event = 0x0400 if i % 2 == 0 else 0x007B
                assert window._post(window._window, native._TRAY_EVENT, packed, event)
            root.after(20, lambda: guard(finish))

        def finish():
            if len(calls) < 47:
                root.after(20, lambda: guard(finish))
                return
            assert len(calls) == 47
            assert ui.popup_open and ui.detail is None
            assert services.connection().enabled
            ui.focus_out(None)
            assert ui.focus_job is not None
            original(anchor, interactive=False)
            assert ui.focus_job is None
            monkeypatch.setattr(popup, "foreground_window", lambda: None)
            ui.hide_if_unfocused()
            assert not ui.popup_open
            short_area = w.RECT(area.left, area.top, area.right, area.top + 210)
            monkeypatch.setattr(
                popup, "monitor_work_area", lambda _: (w.POINT(*anchor), short_area)
            )
            ui.show(anchor, interactive=False)
            assert bounds(ui.hwnd)[3] - bounds(ui.hwnd)[1] == 210
            root.update()
            assert ui.canvas.yview()[1] < 1
            ui.main_index = -1
            ui.focus_main(-1)
            assert ui.buttons[ui.main_index].cget("text") == "Exit"
            assert ui.canvas.yview()[0] > 0
            assert not app.exiting
            ui.activate_main(None)
            assert app.exiting

        def guard(callback):
            try:
                callback()
            except Exception as error:
                errors.append(error)
                root.quit()

        def timeout():
            raise AssertionError("Tk test timed out")

        try:
            root.after(0, lambda: guard(prepare))
            root.after(5000, lambda: guard(timeout))
            app.run()
        finally:
            ui.close()
            for job in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(job)
            root.destroy()

    window = GuiTray(run)
    window._notify = Mock(return_value=True)
    assert window.run()
    if errors:
        raise errors[0]
    assert len(calls) == 47
    assert "A GUI callback failed (RuntimeError)" in caplog.text
    assert "test redaction value" not in caplog.text
    assert window._notify.call_args.args[0] == 2
