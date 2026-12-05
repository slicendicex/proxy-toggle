"""Lifetime adapters for the pinned CustomTkinter 6.0 Windows UI."""

import tkinter as tk
from _tkinter import DONT_WAIT, IDLE_EVENTS, WINDOW_EVENTS

import customtkinter as ctk
from customtkinter.windows.widgets.appearance_mode import AppearanceModeTracker
from customtkinter.windows.widgets.scaling import ScalingTracker
from customtkinter.windows.widgets.scaling.scaling_base_class import CTkScalingBaseClass

from proxy_toggle.ui.design import CARD_PAD_Y, INSET
from proxy_toggle.windows.geometry import (
    bounds,
    check,
    cloak_window,
    get_ancestor,
    monitor_scale,
    repaint_window,
    set_pos,
)

_PAINT_EVENT_LIMIT = 512


class _OwnedTimers:
    def __init__(self, *args, **kwargs):
        self._timers = set()
        super().__init__(*args, **kwargs)

    def after(self, ms, func=None, *args):
        if func is None:
            return super().after(ms)

        def invoke():
            self._timers.discard(job)
            return func(*args)

        job = super().after(ms, invoke)
        self._timers.add(job)
        return job

    def after_cancel(self, identifier):
        super().after_cancel(identifier)
        self._timers.discard(identifier)

    def destroy(self):
        # Tk deletes callback commands on destroy but leaves their after jobs.
        for identifier in tuple(self._timers):
            self.after_cancel(identifier)
        super().destroy()


class HiddenRoot(_OwnedTimers, ctk.CTk):
    # CustomTkinter 6.0's title-bar code calls update() and can dispatch
    # queued Tk events before a window is ready or the mainloop has started.
    _deactivate_windows_window_header_manipulation = True

    def destroy(self):
        super().destroy()
        ScalingTracker.window_dpi_scaling_dict.pop(self, None)
        if self in AppearanceModeTracker.app_list:
            AppearanceModeTracker.app_list.remove(self)
        if not AppearanceModeTracker.app_list:
            AppearanceModeTracker.update_loop_running = False
        if not ScalingTracker.window_widgets_dict:
            ScalingTracker.update_loop_running = False


class FramelessWindow(_OwnedTimers, ctk.CTkToplevel):
    _deactivate_windows_window_header_manipulation = True

    def __init__(self, *args, **kwargs):
        self._installing_ctk_bindings = True
        self.presenting = False
        self._use_cloak = True
        self._needs_new_wrapper = False
        try:
            super().__init__(*args, **kwargs)
        finally:
            self._installing_ctk_bindings = False

    def bind_all(self, sequence=None, func=None, add=None):
        # CTk installs this same focus handler on the hidden root already.
        # Suppress only the constructor's duplicate global registration.
        if self._installing_ctk_bindings and sequence == "<Button-1>" and add:
            return None
        return super().bind_all(sequence, func, add)

    def after(self, ms, func=None, *args):
        if func == ScalingTracker.check_dpi_scaling:
            # The first widget can start CTk's process-wide DPI loop.
            # Its timer must outlive individual toplevels.
            return self._root().after(ms, func, *args)
        return super().after(ms, func, *args)

    def _set_scaling(self, new_widget_scaling, new_window_scaling):
        # Popup fitting owns the size. CTkToplevel's handler also queues a
        # resize and temporarily locks the window to its previous dimensions.
        CTkScalingBaseClass._set_scaling(self, new_widget_scaling, new_window_scaling)

    def sync_monitor_scaling(self, area):
        if ScalingTracker.deactivate_automatic_dpi_awareness:
            return
        scale = monitor_scale(area.left, area.top)
        if scale != ScalingTracker.window_dpi_scaling_dict[self]:
            ScalingTracker.window_dpi_scaling_dict[self] = scale
            ScalingTracker.update_scaling_callbacks_for_window(self)

    def reveal(self, outgoing=None, *, prepare=None):
        self.presenting = True
        try:
            if self._needs_new_wrapper:
                self._replace_cloaked_wrapper()
            self._show_window(prepare)
            if outgoing is not None:
                outgoing.withdraw()
        finally:
            self.presenting = False

    def _show_window(self, prepare):
        hwnd = get_ancestor(self.winfo_id(), 2)
        if self._use_cloak:
            try:
                cloak_window(hwnd, True)
            except OSError:
                self._use_cloak = False
        if not self._use_cloak:
            self._map_window(prepare)
            return

        try:
            self._map_window(prepare)
            repaint_window(hwnd)
            # Expose events queue canvas draws. Bound this window/idle pump
            # so a busy input queue cannot hold the popup hidden indefinitely.
            for _ in range(_PAINT_EVENT_LIMIT):
                if not self.tk.dooneevent(WINDOW_EVENTS | IDLE_EVENTS | DONT_WAIT):
                    break
        except RuntimeError, OSError, tk.TclError:
            self.withdraw()
            self._needs_new_wrapper = True
            raise
        try:
            cloak_window(hwnd, False)
        except OSError:
            self._use_cloak = False
            self._needs_new_wrapper = True
            self._replace_cloaked_wrapper()
            self._map_window(prepare=None)

    def _map_window(self, prepare):
        self.deiconify()
        self.update_idletasks()
        if prepare is not None:
            prepare()

    def _replace_cloaked_wrapper(self):
        old_hwnd = get_ancestor(self.winfo_id(), 2)
        left, top, right, bottom = bounds(old_hwnd)
        self.withdraw()
        # Changing the transient relationship makes Tk replace the Win32
        # wrapper while retaining the existing Tk window and its controls.
        self.transient(self.master)
        self.update_idletasks()
        self.transient("")
        self.update_idletasks()
        hwnd = get_ancestor(self.winfo_id(), 2)
        if hwnd == old_hwnd:
            raise OSError("Tk could not replace the cloaked popup window.")
        check(
            set_pos(hwnd, -1, left, top, right - left, bottom - top, 0x0010),
            "SetWindowPos",
        )
        self._needs_new_wrapper = False

    def destroy(self):
        super().destroy()
        # CTk removes scaling callbacks but leaves the window as a DPI key.
        ScalingTracker.window_dpi_scaling_dict.pop(self, None)


class PopupCard(tk.Frame):
    """Opaque, rectangular popup with a shared scrolling viewport."""

    def __init__(self, host, width, palette, *, height=1):
        super().__init__(host, borderwidth=0, highlightthickness=0)
        self.pack(fill="both", expand=True)
        self.viewport = ctk.CTkFrame(self, corner_radius=0)
        self.viewport.pack(fill="both", expand=True, padx=INSET, pady=CARD_PAD_Y)
        self.canvas = tk.Canvas(self.viewport, borderwidth=0, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scroll = ctk.CTkScrollbar(self.viewport, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.content = ctk.CTkFrame(
            self.canvas, width=width - 2 * INSET, height=height, corner_radius=0
        )
        self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.apply_palette(palette)

    def apply_palette(self, palette):
        background = palette["bg"]
        self.master.configure(fg_color=background)
        self.configure(background=background)
        self.viewport.configure(bg_color=background, fg_color=background)
        self.canvas.configure(background=background)
        self.content.configure(bg_color=background, fg_color=background)

    def measure(self, max_width, max_height):
        self.update_idletasks()
        width, height = self.content.winfo_reqwidth(), self.content.winfo_reqheight()
        self.canvas.configure(scrollregion=(0, 0, width, height))
        padding = self.viewport.pack_info()
        width += 2 * int(padding["padx"])
        height += 2 * int(padding["pady"])
        if height > max_height:
            self.scroll.pack(side="right", fill="y", before=self.canvas)
            width += self.scroll.winfo_reqwidth()
        else:
            self.scroll.pack_forget()
            self.canvas.yview_moveto(0)
        return min(width, max_width), min(height, max_height)

    def resize(self, width, height):
        # Keep Tk's pending geometry in sync with the viewport chosen by fit().
        tk.Wm.geometry(self.master, f"{width}x{height}")
        self.update_idletasks()


class _ImageOwner:
    def destroy(self):
        # CTk unsubscribes when replacing an image, but not when destroying
        # the widget. Shared images must keep their other subscribers.
        if isinstance(self._image, ctk.CTkImage):
            self._image.remove_configure_callback(self._update_image)
        super().destroy()


class ImageLabel(_ImageOwner, ctk.CTkLabel):
    pass


class MenuButton(_OwnedTimers, _ImageOwner, ctk.CTkButton):
    def _draw(self, no_color_updates=False):
        super()._draw(no_color_updates)
        if self._mouse_inside and not self._click_animation_running:
            self._on_enter()
