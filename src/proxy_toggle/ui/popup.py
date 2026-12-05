"""Approved tray menu and the lifecycle of its secondary windows."""

import tkinter as tk
from contextlib import contextmanager

import customtkinter as ctk
from PIL import Image

from proxy_toggle.ui.design import (
    APP_VERSION,
    ASSETS,
    CARD_PAD_Y,
    FONT,
    HEIGHT,
    ICON_SIZE,
    ICONS,
    INSET,
    INTERVALS,
    MAIN_ROWS,
    PALETTES,
    ROW_HEIGHT,
    ROW_WIDTH,
    ROW_Y,
    RULE_Y,
    STATUS_COLORS,
    WIDTH,
    icon_path,
)
from proxy_toggle.ui.drag import WindowDrag
from proxy_toggle.ui.panels import Panel, populate
from proxy_toggle.ui.windows import FramelessWindow, ImageLabel, MenuButton, PopupCard
from proxy_toggle.windows.geometry import (
    bounds,
    check,
    clamp,
    foreground,
    foreground_window,
    get_ancestor,
    get_dpi,
    monitor_work_area,
    popup_origin,
    set_pos,
)


class TrayPopup:
    def __init__(
        self, root, preferences, services, action, *, preview, store=None, startup=None
    ):
        self.root = root
        self.preferences = preferences
        self.services = services
        self.preview = preview
        self.store = store
        self.startup = startup
        self.preference_message = ""
        self.saved_auto_checks = preferences.auto_checks
        self._action = action
        self.detail = None
        self.panel_name = None
        self.popup_open = False
        self.focus_job = None
        self.check_timer = None
        self.fit_job = None
        self.placement = None
        self.fitted_area = None
        self.fitted_dpi = None
        self.main_index = -1
        self.interactive = True
        self.rendered = None
        ctk.set_appearance_mode(preferences.theme)
        self.host = FramelessWindow(self.root)
        self.host.withdraw()
        self.host.overrideredirect(True)
        self.host.title("ProxyToggle")
        self.host.geometry(f"{WIDTH}x{HEIGHT}")
        self.host.bind("<Escape>", lambda event: self.hide())
        self.host.protocol("WM_DELETE_WINDOW", self.hide)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.host.bind("<FocusOut>", self.focus_out)
        for key, step in (
            ("<Tab>", 1),
            ("<Down>", 1),
            ("<Shift-Tab>", -1),
            ("<Up>", -1),
        ):
            self.host.bind(key, lambda event, delta=step: self.focus_main(delta))
        self.host.bind("<Return>", self.activate_main)
        self.host.bind("<space>", self.activate_main)
        self.host.bind("<Prior>", lambda _: self.canvas.yview_scroll(-1, "pages"))
        self.host.bind("<Next>", lambda _: self.canvas.yview_scroll(1, "pages"))
        self.host.bind("<MouseWheel>", self.wheel)
        self.card = PopupCard(
            self.host,
            WIDTH,
            PALETTES[preferences.theme],
            height=HEIGHT - 2 * CARD_PAD_Y,
        )
        self.canvas, self.scroll, self.panel = (
            self.card.canvas,
            self.card.scroll,
            self.card.content,
        )
        tk.Misc.bind(self.panel, "<Configure>", self.content_resized)
        self.header = ctk.CTkFrame(
            self.panel,
            width=ROW_WIDTH,
            height=RULE_Y[0] - CARD_PAD_Y,
            corner_radius=0,
            fg_color="transparent",
        )
        self.header.place(x=0, y=0)
        self.title = self.label(38, 10, 13, bold=True)
        self.version = self.label(WIDTH - INSET, 10, 12, right=True)
        self.mark = ImageLabel(self.panel, text="", width=20, height=20)
        self.mark.place(x=0, y=9 - CARD_PAD_Y)
        self.drag = WindowDrag(
            lambda: self.hwnd,
            begin=self.begin_drag,
            moved=self.on_drag,
        )
        self.drag.bind(self.header, self.title, self.version, self.mark)
        self.card.bind("<ButtonPress-1>", self.start_card_drag)
        self.card.bind("<B1-Motion>", self.drag.move)
        self.card.bind("<ButtonRelease-1>", self.drag.release)
        self.dot = self.label(INSET, 45, 12)
        self.status = self.label(25, 45, 13)
        self.facts = [
            (self.label(INSET, y, 12), self.label(WIDTH - INSET, y, 12, right=True))
            for y in (65, 82, 99)
        ]
        self.rules = []
        for y in RULE_Y:
            rule = ctk.CTkFrame(
                self.panel,
                width=ROW_WIDTH,
                height=1,
                corner_radius=0,
                fg_color="transparent",
            )
            rule.place(x=0, y=y - CARD_PAD_Y)
            self.rules.append(rule)
        self.buttons = []
        self.actions = {}
        self.images = {}
        for theme in PALETTES:
            for icon in ICONS:
                with Image.open(icon_path(theme, icon)) as image:
                    self.images[theme, icon] = ctk.CTkImage(
                        image.copy(), size=(ICON_SIZE, ICON_SIZE)
                    )
            for status in STATUS_COLORS[theme]:
                with Image.open(ASSETS / "tray" / theme / f"{status}.ico") as icon:
                    self.images[theme, status] = ctk.CTkImage(
                        icon.copy(), size=(20, 20)
                    )
        font = ctk.CTkFont(FONT, 13)
        for _ in MAIN_ROWS:
            button = MenuButton(
                self.panel,
                width=ROW_WIDTH,
                height=ROW_HEIGHT,
                corner_radius=8,
                border_spacing=5,
                font=font,
                anchor="w",
                compound="left",
            )
            self.buttons.append(button)
        self.sync()

    def label(self, x, y, size, bold=False, right=False):
        label = ctk.CTkLabel(
            self.panel,
            anchor="e" if right else "w",
            height=18,
            font=ctk.CTkFont(FONT, size, "bold" if bold else "normal"),
        )
        label.place(x=x - INSET, y=y - CARD_PAD_Y, anchor="ne" if right else "nw")
        return label

    @property
    def hwnd(self):
        return get_ancestor(self.host.winfo_id(), 2)

    @property
    def presenting(self):
        return self.host.presenting or (
            self.detail is not None and self.detail.host.presenting
        )

    def action(self, *args):
        if not self.presenting:
            self._action(*args)

    def sync(self):
        theme = self.preferences.theme
        ctk.set_appearance_mode(theme)
        palette = PALETTES[theme]
        self.card.apply_palette(palette)
        self.title.configure(text="ProxyToggle", text_color=palette["fg"])
        self.version.configure(text=f"v{APP_VERSION}", text_color=palette["muted"])
        for rule in self.rules:
            rule.configure(bg_color=palette["border"])
        for index, (button, (key, label, icon)) in enumerate(
            zip(self.buttons, MAIN_ROWS)
        ):
            background = palette["emphasis" if key == "toggle" else "bg"]
            button.configure(
                text=label,
                fg_color=background,
                hover_color=palette["hover"],
                text_color=palette["fg"],
                border_width=1 if index == self.main_index else 0,
                border_color=palette["active"],
                image=self.images[theme, icon],
                command=self.toggle_proxy
                if key == "toggle"
                else lambda name=key: self.action(name),
            )
            button.place(x=0, y=ROW_Y[index] - CARD_PAD_Y)
            self.actions[key] = button
        self.rendered = None
        self.sync_status()

    def sync_status(self):
        theme = self.preferences.theme
        palette = PALETTES[theme]
        view = self.services.connection()
        checking = not self.preview and self.services.checking
        previous, was_checking = self.rendered or (None, None)
        if view == previous and checking == was_checking:
            return
        if previous is None or previous.icon != view.icon:
            self.mark.configure(image=self.images[theme, view.icon])
            color = STATUS_COLORS[theme][view.icon]
            self.dot.configure(text="●", text_color=color)
            self.status.configure(text_color=color)
        if previous is None or previous.enabled != view.enabled:
            self.status.configure(text=view.proxy_label)
        for index, ((label, value), (name, text)) in enumerate(
            zip(self.facts, view.facts)
        ):
            if previous is None:
                label.configure(text=name, text_color=palette["muted"])
                value.configure(text_color=palette["fg"])
            if previous is None or previous.facts[index][1] != text:
                value.configure(text=text)
        toggle_text = {
            True: "Disable proxy",
            False: "Enable proxy",
            None: "Proxy unavailable",
        }[view.enabled]
        for key, text, active in (
            ("toggle", toggle_text, not view.busy and view.enabled is not None),
            (
                "diagnostics",
                "Cancel check" if checking else "Check connection",
                checking or (view.enabled and not view.busy),
            ),
        ):
            button = self.actions[key]
            options = {"text": text, "state": "normal" if active else "disabled"}
            changed = {
                name: value
                for name, value in options.items()
                if button.cget(name) != value
            }
            if changed:
                button.configure(**changed)
        self.rendered = view, checking

    def toggle_proxy(self):
        view, _ = self.rendered
        if view.enabled is not None:
            self.action("toggle", not view.enabled, view.revision)

    def wheel(self, event):
        if self.scroll.winfo_ismapped():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def content_resized(self, _event):
        if self.popup_open and self.host.state() == "normal" and self.fit_job is None:
            self.fit_job = self.root.after(0, self.refit)

    @contextmanager
    def positioning(self):
        try:
            yield
        except RuntimeError, OSError, tk.TclError:
            self.hide()
            self.placement = self.fitted_area = self.fitted_dpi = None
            raise

    def fit(self):
        if not self.popup_open:
            return
        anchor, keep_position = self.placement
        left, top, _, _ = bounds(self.hwnd)
        point = (left, top) if keep_position else anchor
        cursor, area = monitor_work_area(point)
        self.fitted_area = (area.left, area.top, area.right, area.bottom)
        self.host.sync_monitor_scaling(area)
        width, viewport = self.card.measure(
            area.right - area.left, area.bottom - area.top
        )
        if keep_position:
            left, top = clamp(area, left, top, width, viewport)
        else:
            left, top = popup_origin(
                cursor, area, width, viewport, anchored=anchor is not None
            )
        self.card.resize(width, viewport)
        check(
            set_pos(self.hwnd, -1, left, top, width, viewport, 0x0010), "SetWindowPos"
        )
        self.fitted_dpi = get_dpi(self.hwnd)

    def refresh_layout(self):
        if self.popup_open and self.fit_job is None:
            with self.positioning():
                left, top, _, _ = bounds(self.hwnd)
                _, area = monitor_work_area((left, top))
                work = (area.left, area.top, area.right, area.bottom)
                if work != self.fitted_area or get_dpi(self.hwnd) != self.fitted_dpi:
                    self.placement = (None, True)
                    self.fit()
        if self.detail:
            self.detail.refresh_layout()

    def cancel_refit(self):
        if self.fit_job is not None:
            self.root.after_cancel(self.fit_job)
            self.fit_job = None

    def refit(self):
        self.fit_job = None
        with self.positioning():
            self.fit()

    def begin_drag(self):
        self.cancel_focus_check()
        self.cancel_refit()
        self.placement = (None, True)

    def start_card_drag(self, event):
        if event.y < self.card.viewport.winfo_y():
            self.drag.start(event)

    def on_drag(self, _x, _y, area):
        work = (area.left, area.top, area.right, area.bottom)
        if work != self.fitted_area or get_dpi(self.hwnd) != self.fitted_dpi:
            self.cancel_refit()
            self.fit_job = self.root.after(160, self.refit)

    def show(self, anchor, interactive, *, keep_position=False, outgoing=None):
        self.interactive = interactive
        if self.detail:
            foreground(self.detail.hwnd)
            return
        self.cancel_focus_check()
        self.cancel_refit()
        self.popup_open = True
        self.placement = (anchor, keep_position)
        with self.positioning():
            if not keep_position:
                self.canvas.yview_moveto(0)
            self.fit()
            self.host.reveal(outgoing)
        if interactive:
            self.focus()

    def focus(self):
        foreground(self.hwnd)
        self.host.focus_set()

    def tray_click(self, anchor, interactive):
        if self.presenting:
            return
        self.cancel_focus_check()
        if self.popup_open and self.detail is None:
            self.interactive = interactive
            if interactive:
                self.focus()
            return
        if self.detail:
            self.interactive = interactive
            self.close_panel()
        else:
            self.show(anchor, interactive)

    def cancel_focus_check(self):
        if self.focus_job is not None:
            self.root.after_cancel(self.focus_job)
            self.focus_job = None

    def focus_out(self, _event):
        if self.popup_open:
            # A taskbar click delivers focus loss and its shell callback separately.
            self.cancel_focus_check()
            self.focus_job = self.root.after(140, self.hide_if_unfocused)

    def hide_if_unfocused(self):
        self.focus_job = None
        if not self.popup_open:
            return
        if foreground_window() != self.hwnd:
            self.hide()

    def focus_main(self, delta):
        if self.main_index >= 0:
            self.buttons[self.main_index].configure(border_width=0)
        elif delta < 0:
            self.main_index = 0
        self.main_index = (self.main_index + delta) % len(self.buttons)
        button = self.buttons[self.main_index]
        button.configure(border_width=1)
        start, end = self.canvas.yview()
        y = button.winfo_rooty() - self.panel.winfo_rooty()
        height = max(1, self.panel.winfo_height())
        if y < start * height:
            self.canvas.yview_moveto(y / height)
        elif y + button.winfo_height() > end * height:
            self.canvas.yview_moveto(
                (y + button.winfo_height()) / height - (end - start)
            )
        return "break"

    def activate_main(self, _event):
        if self.main_index >= 0:
            self.buttons[self.main_index].invoke()
        return "break"

    def destroy_detail(self):
        if self.detail:
            previous, self.detail = self.detail, None
            self.panel_name = None
            previous.close()

    def open_panel(self, name, *, replace=False):
        if self.presenting:
            return
        self.cancel_focus_check()
        if self.detail and self.panel_name == name and not replace:
            if self.interactive:
                foreground(self.detail.hwnd)
            return
        previous, previous_name = self.detail, self.panel_name
        previous_position = previous.drag_position if replace and previous else None
        rect = bounds(self.hwnd)
        titles = {
            "settings": "Settings",
            "about": "About",
            "licenses": "Third-party licenses",
            "windows_proxy": "Windows proxy settings",
        }
        self.detail = Panel(self, titles[name], 330)
        self.popup_open = False
        self.cancel_refit()
        self.panel_name = name
        self.detail.drag_position = previous_position
        try:
            populate(self.detail, name, self)
            self.detail.show(
                rect,
                self.interactive,
                outgoing=previous.host if previous else self.host,
            )
        except RuntimeError, OSError, tk.TclError:
            self.detail.close()
            self.detail, self.panel_name = previous, previous_name
            self.popup_open = previous is None and self.host.state() == "normal"
            raise
        if previous:
            previous.close()
        if name == "settings" and self.startup:
            self.detail.host.bind(
                "<FocusIn>", lambda _: self.refresh_startup(), add=True
            )

    def close_panel(self):
        if self.presenting or self.detail is None:
            return
        self.cancel_focus_check()
        previous, previous_name, self.detail = self.detail, self.panel_name, None
        self.panel_name = None
        try:
            self.sync_status()
            self.show(
                None,
                self.interactive,
                keep_position=True,
                outgoing=previous.host,
            )
        except RuntimeError, OSError, tk.TclError:
            self.detail, self.panel_name = previous, previous_name
            if self.interactive:
                foreground(previous.hwnd)
            raise
        previous.close()

    def change_theme(self, theme):
        if self.presenting or self.preferences.theme == theme:
            return
        self.preferences.theme = theme
        self.save_preferences()
        self.sync()
        self.open_panel("settings", replace=True)

    def save_preferences(self):
        if self.store:
            try:
                self.store.save(self.preferences)
            except OSError:
                self.preference_message = (
                    "Settings not saved. Automatic checks are off\n"
                    "for this session and may resume after restart."
                    if self.saved_auto_checks and not self.preferences.auto_checks
                    else "Settings not saved. Changes may be lost\nafter restart."
                )
            else:
                self.saved_auto_checks = self.preferences.auto_checks
                self.preference_message = ""
        if self.panel_name == "settings" and not self.preview:
            self.detail.show_preference_feedback(self.preference_message)

    def auto_preferences_changed(self):
        if not self.preview:
            self.services.cancel_automatic_check()
        self.schedule_checks()
        self.save_preferences()

    def refresh_startup(self):
        if self.startup and self.panel_name == "settings":
            self.detail.show_startup_state(self.startup.read())

    def schedule_checks(self, *, reset=True):
        active = self.preferences.auto_checks and (
            self.services.connection().enabled is True
        )
        if self.check_timer and (reset or not active):
            self.root.after_cancel(self.check_timer)
            self.check_timer = None
        if active and self.check_timer is None:
            self.check_timer = self.root.after(
                INTERVALS[self.preferences.interval] * 1000,
                self.auto_check,
            )

    def auto_check(self):
        self.check_timer = None
        try:
            self.action("automatic_check")
        finally:
            self.schedule_checks()

    def hide(self):
        if self.presenting:
            return
        self.cancel_focus_check()
        self.cancel_refit()
        self.popup_open = False
        self.host.withdraw()

    def close(self):
        self.cancel_focus_check()
        self.cancel_refit()
        if self.check_timer is not None:
            self.root.after_cancel(self.check_timer)
            self.check_timer = None
        self.destroy_detail()
        self.host.destroy()
