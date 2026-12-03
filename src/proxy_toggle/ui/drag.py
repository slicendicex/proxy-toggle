"""Drag a frameless tray window using physical Win32 screen coordinates."""

from proxy_toggle.windows.geometry import (
    bounds,
    check,
    cursor_position,
    monitor_work_area,
    set_pos,
)


class WindowDrag:
    def __init__(self, hwnd, begin=None, moved=None):
        self.hwnd = hwnd
        self.begin = begin
        self.moved = moved
        self.offset = None

    def bind(self, *widgets):
        for widget in widgets:
            widget.bind("<ButtonPress-1>", self.start)
            widget.bind("<B1-Motion>", self.move)
            widget.bind("<ButtonRelease-1>", self.release)

    def start(self, _event):
        if self.begin:
            self.begin()
        x, y = cursor_position()
        left, top, _, _ = bounds(self.hwnd())
        self.offset = (x - left, y - top)

    def move(self, _event):
        if self.offset is None:
            return
        hwnd = self.hwnd()
        x, y = cursor_position()
        _, area = monitor_work_area((x, y))
        left, top, right, bottom = bounds(hwnd)
        width, height = right - left, bottom - top
        left = max(area.left, min(x - self.offset[0], area.right - width))
        top = max(area.top, min(y - self.offset[1], area.bottom - height))
        check(
            set_pos(hwnd, None, left, top, 0, 0, 0x0001 | 0x0004 | 0x0010),
            "SetWindowPos",
        )
        if self.moved:
            self.moved(left, top, area)

    def release(self, _event):
        self.offset = None
