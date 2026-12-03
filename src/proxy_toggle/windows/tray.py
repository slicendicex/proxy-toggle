"""Native notification area window and single-instance lifetime."""

import ctypes as ct
import sys
from ctypes import wintypes as w
from typing import Protocol

from proxy_toggle.core.proxy import ProxyManager
from proxy_toggle.ui.tray import TrayController, TrayView

_TRAY_EVENT = 0x8001
_WORK_DONE = 0x8002
_WM_CLOSE = 0x0010
_WM_TIMER = 0x0113
_TIMER = 1
_SYNC_MS = 3000
_ENABLE = 1
_DISABLE = 2
_EXIT = 3
_SAVE_CREDENTIALS = 4
_DELETE_CREDENTIALS = 5
_NAME = "ProxyToggle.Tray"
_MUTEX = r"Local\ProxyToggle.Tray.861D3B78-0674-4414-B178-C15BA3F4D956"


class _Icon(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("window", w.HWND),
        ("id", w.UINT),
        ("flags", w.UINT),
        ("callback", w.UINT),
        ("icon", w.HICON),
        ("tip", w.WCHAR * 128),
        ("state", w.DWORD),
        ("state_mask", w.DWORD),
        ("info", w.WCHAR * 256),
        ("version", w.UINT),
        ("title", w.WCHAR * 64),
        ("info_flags", w.DWORD),
        ("guid", ct.c_byte * 16),
        ("balloon_icon", w.HICON),
    ]


class _IconIdentifier(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("window", w.HWND),
        ("id", w.UINT),
        ("guid", ct.c_byte * 16),
    ]


class _WindowClass(ct.Structure):
    _fields_ = [
        ("style", w.UINT),
        ("procedure", ct.c_void_p),
        ("class_extra", ct.c_int),
        ("window_extra", ct.c_int),
        ("instance", w.HINSTANCE),
        ("icon", w.HICON),
        ("cursor", w.HANDLE),
        ("background", w.HBRUSH),
        ("menu", w.LPCWSTR),
        ("name", w.LPCWSTR),
    ]


class _Message(ct.Structure):
    _fields_ = [*w.MSG._fields_, ("private", w.DWORD)]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _check(result, operation):
    if not result:
        raise RuntimeError(f"{operation} failed (Windows error {ct.get_last_error()}).")
    return result


class NotificationArea:
    """Shared HWND, session mutex and Shell registration for both tray presentations."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("The notification area requires Windows.")
        user = ct.WinDLL("user32", use_last_error=True)
        shell = ct.WinDLL("shell32", use_last_error=True)
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        hwnd, uint, ptr, boolean = w.HWND, w.UINT, ct.c_void_p, w.BOOL
        result = ct.c_ssize_t
        self._create_mutex = _bind(
            kernel, "CreateMutexW", w.HANDLE, ptr, boolean, w.LPCWSTR
        )
        self._close_handle = _bind(kernel, "CloseHandle", boolean, w.HANDLE)
        self._module = _bind(kernel, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)
        self._register = _bind(user, "RegisterClassW", w.ATOM, ct.POINTER(_WindowClass))
        self._unregister = _bind(
            user, "UnregisterClassW", boolean, w.LPCWSTR, w.HINSTANCE
        )
        self._create = _bind(
            user,
            "CreateWindowExW",
            hwnd,
            w.DWORD,
            w.LPCWSTR,
            w.LPCWSTR,
            w.DWORD,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            hwnd,
            w.HMENU,
            w.HINSTANCE,
            ptr,
        )
        self._destroy = _bind(user, "DestroyWindow", boolean, hwnd)
        self._default = _bind(
            user, "DefWindowProcW", result, hwnd, uint, w.WPARAM, w.LPARAM
        )
        self._post = _bind(
            user, "PostMessageW", boolean, hwnd, uint, w.WPARAM, w.LPARAM
        )
        self._timer = _bind(user, "SetTimer", ct.c_size_t, hwnd, ct.c_size_t, uint, ptr)
        self._kill_timer = _bind(user, "KillTimer", boolean, hwnd, ct.c_size_t)
        self._register_message = _bind(user, "RegisterWindowMessageW", uint, w.LPCWSTR)
        self._notify = _bind(
            shell, "Shell_NotifyIconW", boolean, w.DWORD, ct.POINTER(_Icon)
        )
        self._icon_rect = _bind(
            shell,
            "Shell_NotifyIconGetRect",
            w.LONG,
            ct.POINTER(_IconIdentifier),
            ct.POINTER(w.RECT),
        )
        self._cursor = _bind(user, "GetCursorPos", boolean, ct.POINTER(w.POINT))
        self._procedure = ct.WINFUNCTYPE(result, hwnd, uint, w.WPARAM, w.LPARAM)(
            self._handle
        )
        self._taskbar_created = _check(
            self._register_message("TaskbarCreated"), "RegisterWindowMessage"
        )
        self._window = None
        self._visible = False
        self._closing = False

    def run(self) -> bool:
        """Return false if another tray already holds the session mutex."""
        mutex = _check(self._create_mutex(None, False, _MUTEX), "CreateMutex")
        already_running = ct.get_last_error() == 183
        try:
            if already_running:
                return False
            self._run_window()
            return True
        finally:
            _check(self._close_handle(mutex), "CloseHandle")

    def _run_window(self) -> None:
        instance = _check(self._module(None), "GetModuleHandle")
        window_class = _WindowClass(
            procedure=ct.cast(self._procedure, ct.c_void_p),
            instance=instance,
            name=_NAME,
        )
        _check(self._register(ct.byref(window_class)), "RegisterClass")
        try:
            self._window = _check(
                self._create(
                    0, _NAME, _NAME, 0, 0, 0, 0, 0, None, None, instance, None
                ),
                "CreateWindow",
            )
            try:
                _check(self._timer(self._window, _TIMER, _SYNC_MS, None), "SetTimer")
                self._serve()
            finally:
                self._closing = True
                self._kill_timer(self._window, _TIMER)
                try:
                    if self._visible:
                        self._notify(2, ct.byref(self._icon_data()))
                    self._finish()
                finally:
                    _check(self._destroy(self._window), "DestroyWindow")
        finally:
            _check(self._unregister(_NAME, instance), "UnregisterClass")

    def _serve(self) -> None:
        raise NotImplementedError

    def _finish(self) -> None:
        raise NotImplementedError

    def _handle(self, window, message, wparam, lparam):
        return self._default(window, message, wparam, lparam)

    def _icon_data(self) -> _Icon:
        return _Icon(size=ct.sizeof(_Icon), window=self._window, id=1)

    def _publish_icon(self, handle: int, tooltip: str) -> None:
        icon = self._icon_data()
        icon.flags = 0x87  # NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP
        icon.callback = _TRAY_EVENT
        icon.icon = handle
        icon.tip = tooltip
        if self._visible and self._notify(1, ct.byref(icon)):  # NIM_MODIFY
            return
        self._visible = bool(self._notify(0, ct.byref(icon)))  # NIM_ADD
        if self._visible:
            icon.version = 4
            if not self._notify(4, ct.byref(icon)):  # NIM_SETVERSION
                self._notify(2, ct.byref(icon))
                self._visible = False

    def _anchor(self) -> tuple[int, int]:
        anchor = _IconIdentifier(
            size=ct.sizeof(_IconIdentifier), window=self._window, id=1
        )
        rect = w.RECT()
        if self._icon_rect(ct.byref(anchor), ct.byref(rect)) == 0:
            return rect.left, rect.bottom
        point = w.POINT()
        _check(self._cursor(ct.byref(point)), "GetCursorPos")
        return point.x, point.y


class _CredentialDialog(Protocol):
    def manage(self, parent: int | None, *, delete: bool) -> None: ...


class TrayWindow(NotificationArea):
    def __init__(
        self,
        manager: ProxyManager,
        *,
        credential_dialog: _CredentialDialog | None = None,
    ) -> None:
        super().__init__()
        self._credential_dialog = credential_dialog
        user = ct.WinDLL("user32", use_last_error=True)
        hwnd, uint, ptr, boolean = w.HWND, w.UINT, ct.c_void_p, w.BOOL
        self._get_message = _bind(
            user, "GetMessageW", boolean, ct.POINTER(_Message), hwnd, uint, uint
        )
        self._dispatch = _bind(
            user, "DispatchMessageW", ct.c_ssize_t, ct.POINTER(_Message)
        )
        self._quit = _bind(user, "PostQuitMessage", None, ct.c_int)
        self._load_icon = _bind(user, "LoadIconW", w.HICON, w.HINSTANCE, ptr)
        self._new_menu = _bind(user, "CreatePopupMenu", w.HMENU)
        self._append = _bind(
            user, "AppendMenuW", boolean, w.HMENU, uint, ct.c_size_t, w.LPCWSTR
        )
        self._foreground = _bind(user, "SetForegroundWindow", boolean, hwnd)
        self._popup = _bind(
            user,
            "TrackPopupMenu",
            boolean,
            w.HMENU,
            uint,
            ct.c_int,
            ct.c_int,
            ct.c_int,
            hwnd,
            ptr,
        )
        self._destroy_menu = _bind(user, "DestroyMenu", boolean, w.HMENU)
        self._icons = {
            state: _check(self._load_icon(None, resource), "LoadIcon")
            for state, resource in ((False, 32512), (True, 32516), (None, 32515))
        }
        self._in_menu = False
        self._error = None
        self._controller = TrayController(manager, self._wake, self._show_icon)

    def _serve(self) -> None:
        self._show_icon(self._controller.view)
        self._controller.refresh()
        message = _Message()
        while (status := self._get_message(ct.byref(message), None, 0, 0)) > 0:
            self._dispatch(ct.byref(message))
        if status < 0:
            _check(False, "GetMessage")
        if self._error is not None:
            raise self._error

    def _finish(self) -> None:
        # Keep HWND valid until callbacks from in-flight work finish.
        self._controller.close()

    def _show_icon(self, view: TrayView) -> None:
        self._publish_icon(self._icons[view.enabled], view.tooltip)

    def _wake(self) -> None:
        # The next timer message also checks completed work if posting fails.
        self._post(self._window, _WORK_DONE, 0, 0)

    def _handle(self, window, message, wparam, lparam):
        try:
            if self._closing and message in (
                _TRAY_EVENT,
                _WORK_DONE,
                _WM_TIMER,
                _WM_CLOSE,
                self._taskbar_created,
            ):
                return 0
            if message == _TRAY_EVENT:
                event = lparam & 0xFFFF
                if event == 0x007B and not self._in_menu:  # WM_CONTEXTMENU
                    self._show_menu()
            elif message == _WORK_DONE:
                self._controller.finish()
            elif message == _WM_TIMER and wparam == _TIMER:
                previous = self._controller.view
                self._controller.finish()
                if not self._closing:
                    if previous == self._controller.view:
                        # Modify detects a lost registration if the restart broadcast was missed.
                        self._show_icon(self._controller.view)
                    self._controller.refresh()
            elif message == self._taskbar_created:
                self._visible = False
                self._show_icon(self._controller.view)
            elif message == _WM_CLOSE:
                self._begin_shutdown(0)
            else:
                return self._default(window, message, wparam, lparam)
        except Exception as error:
            self._error = error
            self._begin_shutdown(1)
        return 0

    def _begin_shutdown(self, exit_code: int) -> None:
        if not self._closing:
            self._closing = True
            self._controller.begin_shutdown()
            self._quit(exit_code)

    def _show_menu(self) -> None:
        menu = _check(self._new_menu(), "CreatePopupMenu")
        self._in_menu = True
        try:
            view = self._controller.view
            items = [
                (1, 0, view.tooltip),
                (0, _ENABLE, "Enable manual proxy"),
                (0, _DISABLE, "Disable manual proxy"),
            ]
            dialog = self._credential_dialog
            if dialog is not None:
                items.extend(
                    (
                        (0, _SAVE_CREDENTIALS, "Save or replace proxy credentials…"),
                        (0, _DELETE_CREDENTIALS, "Delete proxy credentials…"),
                    )
                )
            items.append((0, _EXIT, "Exit"))
            for flags, item, text in items:
                _check(self._append(menu, flags, item, text), "AppendMenu")
            x, y = self._anchor()
            self._foreground(self._window)
            choice = self._popup(menu, 0x182, x, y, 0, self._window, None)
            if self._closing:
                return
            self._post(self._window, 0, 0, 0)  # Allow subsequent menus to dismiss.
            self._notify(3, ct.byref(self._icon_data()))  # Return focus to the tray.
            if choice in (_ENABLE, _DISABLE):
                self._controller.set_enabled(choice == _ENABLE)
            elif dialog is not None and choice in (
                _SAVE_CREDENTIALS,
                _DELETE_CREDENTIALS,
            ):
                dialog.manage(self._window, delete=choice == _DELETE_CREDENTIALS)
            elif choice == _EXIT:
                self._begin_shutdown(0)
        finally:
            self._in_menu = False
            _check(self._destroy_menu(menu), "DestroyMenu")
