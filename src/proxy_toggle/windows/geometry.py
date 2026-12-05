"""Native coordinates and monitor work areas for frameless Tk windows."""

import ctypes as ct
from ctypes import wintypes as w

from proxy_toggle.windows.tray import _bind as bind
from proxy_toggle.windows.tray import _check as check


class MonitorInfo(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("monitor", w.RECT),
        ("work", w.RECT),
        ("flags", w.DWORD),
    ]


user = ct.WinDLL("user32", use_last_error=True)
get_cursor = bind(user, "GetCursorPos", w.BOOL, ct.POINTER(w.POINT))
get_rect = bind(user, "GetWindowRect", w.BOOL, w.HWND, ct.POINTER(w.RECT))
get_ancestor = bind(user, "GetAncestor", w.HWND, w.HWND, w.UINT)
monitor_from_point = bind(user, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
get_monitor = bind(user, "GetMonitorInfoW", w.BOOL, w.HANDLE, ct.POINTER(MonitorInfo))
set_pos = bind(
    user,
    "SetWindowPos",
    w.BOOL,
    w.HWND,
    w.HWND,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    w.UINT,
)
foreground = bind(user, "SetForegroundWindow", w.BOOL, w.HWND)
foreground_window = bind(user, "GetForegroundWindow", w.HWND)
set_dpi_context = bind(user, "SetProcessDpiAwarenessContext", w.BOOL, w.HANDLE)
get_dpi = bind(user, "GetDpiForWindow", w.UINT, w.HWND)
redraw = bind(user, "RedrawWindow", w.BOOL, w.HWND, ct.c_void_p, w.HRGN, w.UINT)
dwm = ct.WinDLL("dwmapi")
set_dwm_attribute = bind(
    dwm, "DwmSetWindowAttribute", ct.c_long, w.HWND, w.DWORD, ct.c_void_p, w.DWORD
)
shcore = ct.WinDLL("shcore")
get_monitor_dpi = bind(
    shcore,
    "GetDpiForMonitor",
    ct.c_long,
    w.HANDLE,
    ct.c_int,
    ct.POINTER(w.UINT),
    ct.POINTER(w.UINT),
)


def bounds(hwnd):
    rect = w.RECT()
    check(get_rect(hwnd, ct.byref(rect)), "GetWindowRect")
    return [rect.left, rect.top, rect.right, rect.bottom]


def monitor_work_area(anchor):
    point = w.POINT()
    if anchor is None:
        check(get_cursor(ct.byref(point)), "GetCursorPos")
    else:
        point.x, point.y = anchor
    monitor = monitor_from_point(point, 2)
    info = MonitorInfo(ct.sizeof(MonitorInfo))
    check(get_monitor(monitor, ct.byref(info)), "GetMonitorInfoW")
    return point, info.work


def monitor_scale(x, y):
    monitor = monitor_from_point(w.POINT(x, y), 2)
    dpi_x, dpi_y = w.UINT(), w.UINT()
    result = get_monitor_dpi(monitor, 0, ct.byref(dpi_x), ct.byref(dpi_y))
    if result:
        raise OSError(f"GetDpiForMonitor failed (HRESULT 0x{result & 0xFFFFFFFF:08X}).")
    return (dpi_x.value + dpi_y.value) / 192


def cloak_window(hwnd, cloaked):
    value = w.BOOL(cloaked)
    result = set_dwm_attribute(hwnd, 13, ct.byref(value), ct.sizeof(value))
    if result:
        raise OSError(
            f"DwmSetWindowAttribute failed (HRESULT 0x{result & 0xFFFFFFFF:08X})."
        )


def repaint_window(hwnd):
    # Invalidate and synchronously send paint messages to the child HWNDs too.
    check(redraw(hwnd, None, None, 0x0001 | 0x0080 | 0x0100), "RedrawWindow")


def popup_origin(point, area, width, height, *, anchored):
    if not anchored:
        x, y = area.left + 24, area.top + 24
        if x <= point.x < x + width and y <= point.y < y + height:
            x, y = area.right - width - 24, area.bottom - height - 24
    else:
        x, y = point.x - width + 10, point.y - height - 8
    return clamp(area, x, y, width, height)


def clamp(area, x, y, width, height):
    return (
        max(area.left, min(x, area.right - width)),
        max(area.top, min(y, area.bottom - height)),
    )


def cursor_position():
    point = w.POINT()
    check(get_cursor(ct.byref(point)), "GetCursorPos")
    return point.x, point.y
