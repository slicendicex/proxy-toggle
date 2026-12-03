"""Queue native activation while Tcl owns the Windows message loop."""

import ctypes as ct
from ctypes import wintypes as w
from queue import Empty, SimpleQueue

from proxy_toggle.ui.design import ASSETS
from proxy_toggle.ui.session import TrayStatus
from proxy_toggle.windows.geometry import set_dpi_context
from proxy_toggle.windows.tray import (
    _TIMER,
    _TRAY_EVENT,
    _WM_CLOSE,
    _WM_TIMER,
    NotificationArea,
    _bind,
    _check,
)

_CONTEXT = 0x007B
_LEFT_UP = 0x0202
_SELECT = 0x0400
_KEYSELECT = 0x0401
_ACTIVATIONS = (_CONTEXT, _LEFT_UP, _SELECT, _KEYSELECT)
_APPEARANCE_MESSAGES = (0x001A, 0x007E, 0x031A)


def taskbar_palette() -> str:
    import winreg

    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_QUERY_VALUE
        ) as key:
            light, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
    except OSError:
        return "dark"
    return "light" if light == 1 else "dark"


class GuiTray(NotificationArea):
    def __init__(self, run_gui) -> None:
        super().__init__()
        self._run_gui = run_gui
        self._events = SimpleQueue()
        self._left_event = None
        self._icon_key = None
        self._owned_icon = None
        user = ct.WinDLL("user32", use_last_error=True)
        self._message_time = _bind(user, "GetMessageTime", w.LONG)
        self._find = _bind(user, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
        self._dpi = _bind(user, "GetDpiForWindow", w.UINT, w.HWND)
        self._metric = _bind(user, "GetSystemMetricsForDpi", ct.c_int, ct.c_int, w.UINT)
        self._load = _bind(
            user,
            "LoadImageW",
            w.HANDLE,
            w.HINSTANCE,
            w.LPCWSTR,
            w.UINT,
            ct.c_int,
            ct.c_int,
            w.UINT,
        )
        self._destroy_icon = _bind(user, "DestroyIcon", w.BOOL, w.HICON)

    def _run_window(self) -> None:
        # Set awareness before creating either the tray HWND or Tk windows.
        set_dpi_context(w.HANDLE(-3))
        super()._run_window()

    def _serve(self) -> None:
        self._run_gui(self)

    def _finish(self) -> None:
        if self._owned_icon:
            _check(self._destroy_icon(self._owned_icon), "DestroyIcon")
            self._owned_icon = None

    def _handle(self, window, message, wparam, lparam):
        # Never enter Tk or invoke app callbacks from WndProc.
        if message == _WM_CLOSE:
            return 0
        if self._closing:
            return super()._handle(window, message, wparam, lparam)
        if message == _TRAY_EVENT:
            event = lparam & 0xFFFF
            if event in _ACTIVATIONS:
                self._queue_activation(event, wparam)
            return 0
        if message == self._taskbar_created:
            self._events.put(("restart", None))
            return 0
        if (
            message == _WM_TIMER and wparam == _TIMER
        ) or message in _APPEARANCE_MESSAGES:
            self._events.put(("refresh", None))
            return 0
        return super()._handle(window, message, wparam, lparam)

    def _queue_activation(self, event, wparam):
        if event in (_LEFT_UP, _SELECT):
            stamp = self._message_time()
            previous = self._left_event
            self._left_event = (event, wparam, stamp)
            if (
                previous
                and previous[0] != event
                and previous[1] == wparam
                and 0 <= stamp - previous[2] <= 40
            ):
                self._left_event = None
                return
        else:
            self._left_event = None
        point = None
        if event not in (_KEYSELECT, _LEFT_UP):
            point = (ct.c_short(wparam).value, ct.c_short(wparam >> 16).value)
        self._events.put(("activate", point))

    def next_event(self):
        try:
            event, point = self._events.get_nowait()
        except Empty:
            return None
        if event == "restart":
            self._visible = False
        if event == "activate" and (point is None or point == (-1, -1)):
            point = self._anchor()
        return event, point

    def show_status(self, state: TrayStatus, tooltip: str) -> None:
        palette = taskbar_palette()
        taskbar = self._find("Shell_TrayWnd", None)
        dpi = self._dpi(taskbar) if taskbar else 96
        size = self._metric(49, dpi or 96) or 16
        key = palette, state, size
        if key != self._icon_key:
            path = ASSETS / "tray" / palette / f"{state}.ico"
            icon = _check(self._load(None, str(path), 1, size, size, 0x10), "LoadImage")
            previous, self._owned_icon = self._owned_icon, icon
            self._icon_key = key
            try:
                self._publish_icon(icon, tooltip)
            finally:
                if previous:
                    _check(self._destroy_icon(previous), "DestroyIcon")
        else:
            self._publish_icon(self._owned_icon, tooltip)
