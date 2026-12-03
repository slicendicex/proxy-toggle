"""Lifetime adapters for the pinned CustomTkinter 6.0 Windows UI."""

import customtkinter as ctk
from customtkinter.windows.widgets.appearance_mode import AppearanceModeTracker
from customtkinter.windows.widgets.scaling import ScalingTracker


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

    def destroy(self):
        super().destroy()
        # CTk removes scaling callbacks but leaves the window as a DPI key.
        ScalingTracker.window_dpi_scaling_dict.pop(self, None)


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
