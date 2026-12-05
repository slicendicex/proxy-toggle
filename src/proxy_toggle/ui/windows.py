"""Lifetime adapters for the pinned CustomTkinter 6.0 Windows UI."""

import tkinter as tk

import customtkinter as ctk
from customtkinter.windows.widgets.appearance_mode import AppearanceModeTracker
from customtkinter.windows.widgets.scaling import ScalingTracker
from customtkinter.windows.widgets.scaling.scaling_base_class import CTkScalingBaseClass

from proxy_toggle.ui.design import CARD_PAD_Y, CORNER_RADIUS, INSET
from proxy_toggle.windows.geometry import bounds, get_ancestor, round_window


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

    def destroy(self):
        super().destroy()
        # CTk removes scaling callbacks but leaves the window as a DPI key.
        ScalingTracker.window_dpi_scaling_dict.pop(self, None)


class PopupCard(ctk.CTkFrame):
    """Shared popup border, viewport and window outline."""

    def __init__(self, host, width, palette, *, height=1):
        super().__init__(host, corner_radius=CORNER_RADIUS, border_width=1)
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
        self._outline = None
        tk.Misc.bind(self, "<Configure>", self._clip)
        self.apply_palette(palette)

    def apply_palette(self, palette):
        background, border = palette["bg"], palette["border"]
        self.master.configure(fg_color=border)
        self.configure(bg_color=border, fg_color=background, border_color=border)
        self.viewport.configure(fg_color=background)
        self.canvas.configure(background=background)
        self.content.configure(bg_color=background, fg_color=background)

    def measure(self, max_width, max_height):
        self.update_idletasks()
        width, height = self.content.winfo_reqwidth(), self.content.winfo_reqheight()
        self.canvas.configure(scrollregion=(0, 0, width, height))
        width += 2 * int(self._apply_widget_scaling(INSET))
        height += 2 * int(self._apply_widget_scaling(CARD_PAD_Y))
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
        self._clip()

    def _clip(self, _event=None):
        hwnd = get_ancestor(self.master.winfo_id(), 2)
        left, top, right, bottom = bounds(hwnd)
        radius = round(self._apply_widget_scaling(CORNER_RADIUS))
        outline = (hwnd, right - left, bottom - top, radius)
        if outline != self._outline:
            round_window(*outline)
            self._outline = outline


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
