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
set_window_region = bind(user, "SetWindowRgn", ct.c_int, w.HWND, w.HRGN, w.BOOL)
gdi = ct.WinDLL("gdi32", use_last_error=True)
create_round_region = bind(
    gdi,
    "CreateRoundRectRgn",
    w.HRGN,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    ct.c_int,
    ct.c_int,
)
delete_object = bind(gdi, "DeleteObject", w.BOOL, w.HGDIOBJ)


def round_window(hwnd, width, height, radius):
    diameter = min(2 * radius, width, height)
    region = check(
        # GDI leaves the bottom and right coordinates out of the region.
        create_round_region(0, 0, width + 1, height + 1, diameter, diameter),
        "CreateRoundRectRgn",
    )
    try:
        check(set_window_region(hwnd, region, True), "SetWindowRgn")
    except RuntimeError:
        # Windows takes ownership only on success.
        delete_object(region)
        raise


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


def position(hwnd, anchor):
    point, area = monitor_work_area(anchor)
    left, top, right, bottom = bounds(hwnd)
    width, height = right - left, bottom - top
    if anchor is None:
        x, y = area.left + 24, area.top + 24
        if x <= point.x < x + width and y <= point.y < y + height:
            x, y = area.right - width - 24, area.bottom - height - 24
    else:
        x, y = point.x - width + 10, point.y - height - 8
    x, y = clamp(area, x, y, width, height)
    check(set_pos(hwnd, w.HWND(-1), x, y, 0, 0, 0x0001 | 0x0010), "SetWindowPos")


def clamp(area, x, y, width, height):
    return (
        max(area.left, min(x, area.right - width)),
        max(area.top, min(y, area.bottom - height)),
    )


def cursor_position():
    point = w.POINT()
    check(get_cursor(ct.byref(point)), "GetCursorPos")
    return point.x, point.y
