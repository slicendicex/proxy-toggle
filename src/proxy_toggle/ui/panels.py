"""Settings, About and supporting tray panels."""

import os
import tkinter as tk

import customtkinter as ctk
from PIL import Image

from proxy_toggle.ui.design import (
    APP_VERSION,
    ASSETS,
    FONT,
    INSET,
    INTERVALS,
    PALETTES,
)
from proxy_toggle.ui.drag import WindowDrag
from proxy_toggle.ui.windows import FramelessWindow, ImageLabel, MenuButton, PopupCard
from proxy_toggle.windows.geometry import (
    bounds,
    check,
    clamp,
    foreground,
    get_ancestor,
    get_dpi,
    monitor_work_area,
    set_pos,
)


class Panel:
    def __init__(self, ui, title, width):
        self.ui = ui
        self.palette = PALETTES[ui.preferences.theme]
        self.host = FramelessWindow(ui.root)
        self.host.withdraw()
        self.host.overrideredirect(True)
        self.host.title(title)
        self.card = PopupCard(self.host, width, self.palette)
        self.canvas, self.frame = self.card.canvas, self.card.content
        ctk.CTkFrame(
            self.frame, width=width - 2 * INSET, height=1, fg_color="transparent"
        ).pack(side="bottom")
        self.controls = []
        self.index = -1
        self.fit_job = None
        self.drag_position = None
        self.drag = WindowDrag(
            lambda: self.hwnd, begin=self.cancel_refit, moved=self.on_drag
        )
        self.choices = None
        self.choice_buttons = []
        tk.Misc.bind(self.frame, "<Configure>", self.content_resized)
        self.host.bind("<Escape>", self.escape)
        self.host.bind("<Tab>", lambda _: self.focus_step(1))
        self.host.bind("<Shift-Tab>", lambda _: self.focus_step(-1))
        self.host.bind("<MouseWheel>", self.wheel)
        self.host.bind("<Prior>", lambda _: self.canvas.yview_scroll(-1, "pages"))
        self.host.bind("<Next>", lambda _: self.canvas.yview_scroll(1, "pages"))
        self.host.protocol("WM_DELETE_WINDOW", self.ui.close_panel)

    @property
    def hwnd(self):
        return get_ancestor(self.host.winfo_id(), 2)

    def show(self, rect, interactive, *, outgoing=None):
        left, top, right, bottom = rect
        point = self.drag_position or (
            left + (right - left) // 2,
            top + (bottom - top) // 2,
        )
        _, area = monitor_work_area(point)
        self.placement = (rect, area)
        self.fit(rect, area)
        self.host.reveal(outgoing, prepare=self.focus_first if interactive else None)
        if interactive:
            foreground(self.hwnd)
            if self.index >= 0:
                self.controls[self.index].focus_set()

    def focus_first(self):
        self.focus_step(1)

    def refit(self, rect, area):
        self.fit_job = None
        self.fit(rect, area)

    def content_resized(self, _event):
        if self.fit_job is None and self.host.state() == "normal":
            self.fit_job = self.host.after(0, lambda: self.refit(*self.placement))

    def refresh_layout(self):
        if self.fit_job is not None:
            return
        rect, area = self.placement
        left, top, _, _ = bounds(self.hwnd)
        _, current = monitor_work_area((left, top))
        if (current.left, current.top, current.right, current.bottom) != (
            area.left,
            area.top,
            area.right,
            area.bottom,
        ) or get_dpi(self.hwnd) != self.fitted_dpi:
            self.placement = (rect, current)
            self.fit(*self.placement)

    def close(self):
        self.cancel_refit()
        self.host.destroy()

    def cancel_refit(self):
        if self.fit_job is not None:
            self.host.after_cancel(self.fit_job)
            self.fit_job = None

    def on_drag(self, x, y, area):
        self.drag_position = (x, y)
        rect, previous = self.placement
        self.placement = (rect, area)
        if (area.left, area.top, area.right, area.bottom) != (
            previous.left,
            previous.top,
            previous.right,
            previous.bottom,
        ) or get_dpi(self.hwnd) != self.fitted_dpi:
            self.cancel_refit()
            self.fit_job = self.host.after(160, lambda: self.refit(*self.placement))

    def escape(self, _event):
        if self.ui.presenting:
            return "break"
        if self.choices:
            self.close_choices()
        else:
            self.ui.close_panel()
        return "break"

    def close_choices(self):
        if self.choices is None:
            return
        focused = self.controls[self.index] if self.index >= 0 else None
        if focused in self.choice_buttons:
            focused = self.interval_selector
            focused.focus_set()
        self.controls = [
            item for item in self.controls if item not in self.choice_buttons
        ]
        self.index = self.controls.index(focused) if focused is not None else -1
        self.choice_buttons.clear()
        self.choices.place_forget()
        self.choices.destroy()
        self.choices = None

    def fit(self, rect, area):
        if not self.host.winfo_exists():
            return
        self.host.sync_monitor_scaling(area)
        width, viewport = self.card.measure(
            area.right - area.left, max(1, area.bottom - area.top - 12)
        )
        left, top, right, bottom = rect
        if self.drag_position is not None:
            x, y = self.drag_position
        else:
            x, y = (left + right - width) // 2, (top + bottom - viewport) // 2
        x, y = clamp(area, x, y, width, viewport)
        self.card.resize(width, viewport)
        check(set_pos(self.hwnd, -1, x, y, width, viewport, 0x0010), "SetWindowPos")
        self.fitted_dpi = get_dpi(self.hwnd)

    def wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def focus_step(self, delta):
        if self.index >= 0:
            self.controls[self.index].configure(border_color=self.palette["border"])
        elif delta < 0:
            self.index = 0
        for _ in self.controls:
            self.index = (self.index + delta) % len(self.controls)
            control = self.controls[self.index]
            if control.cget("state") != "disabled":
                control.configure(border_color=self.palette["active"])
                control.focus_set()
                y = control.winfo_rooty() - self.frame.winfo_rooty()
                height = max(1, self.frame.winfo_height())
                start, end = self.canvas.yview()
                if y < start * height:
                    self.canvas.yview_moveto(y / height)
                elif y + control.winfo_height() > end * height:
                    self.canvas.yview_moveto(
                        (y + control.winfo_height()) / height - (end - start)
                    )
                break
        return "break"

    def label(self, text, *, heading=False, muted=False, center=False, parent=None):
        return ImageLabel(
            parent or self.frame,
            text=text,
            anchor="center" if center else "w",
            justify="center" if center else "left",
            font=ctk.CTkFont(
                FONT, 16 if heading else 13, "bold" if heading else "normal"
            ),
            text_color=self.palette["muted" if muted else "fg"],
            height=24,
        )

    def text(self, text, **options):
        widget = self.label(text, **options)
        widget.pack(fill="x", pady=2)
        return widget

    def heading(self, text, icon=None):
        widget = self.label(text, heading=True)
        if icon:
            widget.configure(
                image=self.ui.images[self.ui.preferences.theme, icon],
                compound="left",
                text="  " + text,
            )
        widget.pack(fill="x", pady=(0, 6))
        self.drag.bind(widget)

    def rule(self):
        rule = tk.Frame(self.frame, background=self.palette["border"], height=1)
        rule.pack(fill="x", pady=8)
        return rule

    def row(self):
        row = ctk.CTkFrame(self.frame, fg_color="transparent")
        row.pack(fill="x", pady=3)
        return row

    def button(
        self,
        text,
        command,
        *,
        parent=None,
        state="normal",
        primary=False,
        icon=None,
        width=140,
        height=32,
    ):
        button = MenuButton(
            parent or self.frame,
            text=text,
            command=command,
            state=state,
            height=height,
            width=width,
            font=ctk.CTkFont(FONT, 13),
            corner_radius=8,
            border_width=1,
            text_color=self.palette["fg"],
            text_color_disabled="#777777",
            border_color=self.palette["border"],
            hover_color=self.palette["hover"],
            fg_color=self.palette["emphasis" if primary else "bg"],
        )
        if icon:
            button.configure(
                image=self.ui.images[self.ui.preferences.theme, icon],
                compound="left",
                anchor="w",
            )
        tk.Misc.bind(button, "<Return>", lambda _: button.invoke())
        tk.Misc.bind(button, "<space>", lambda _: button.invoke())
        self.controls.append(button)
        if parent is None:
            button.pack(fill="x", pady=3)
        return button

    def switch(self, parent, selected, on_change, *, enabled=True):
        def changed():
            on_change(bool(switch.get()))

        switch = ctk.CTkSwitch(
            parent,
            text="",
            width=42,
            switch_width=38,
            switch_height=20,
            border_width=1,
            border_color=self.palette["border"],
            progress_color=self.palette["active"],
            command=changed,
            state="normal" if enabled else "disabled",
        )
        if selected:
            switch.select()
        switch.pack(side="right")
        if enabled:

            def keyboard_toggle(_):
                if switch.cget("state") != "disabled":
                    switch.toggle()

            switch.bind("<Return>", keyboard_toggle)
            switch.bind("<space>", keyboard_toggle)
        self.controls.append(switch)
        return switch

    def footer(self, *buttons):
        row = self.row()
        for text, callback, primary in buttons:
            self.button(text, callback, parent=row, primary=primary).pack(
                side="left", expand=True, fill="x", padx=3, pady=(0, 5)
            )


def populate(panel, name, ui):
    services = ui.services
    close = ui.close_panel
    if name == "settings":
        settings(panel, ui)
    elif name == "about":
        about(panel, ui)
    elif name == "licenses":
        panel.heading("Third-party licenses")
        notices = ctk.CTkTextbox(panel.frame, width=300, height=240, wrap="word")
        notices.pack(pady=8, fill="x")
        notices.insert(
            "1.0", (ASSETS / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
        )
        notices.configure(state="disabled")
        panel.footer(("Close", lambda: ui.open_panel("about"), True))
    elif name == "windows_proxy":
        panel.heading("Windows proxy settings", "globe")
        panel.rule()
        if ui.preview:
            panel.text("Sample proxy endpoint")
            panel.text(services.proxy_endpoint(), muted=True)
        else:
            panel.text("Could not open Windows proxy settings.")
        panel.footer(("Close", close, True))
    panel.text("", muted=True).configure(height=3)


def settings(panel, ui):
    preferences = ui.preferences
    panel.heading("Settings", "settings")
    panel.rule()
    panel.text("Appearance", heading=True)
    row = panel.row()
    panel.label("Theme", parent=row).pack(side="left")
    for theme in ("dark", "light"):
        panel.button(
            theme.title(),
            lambda value=theme: ui.change_theme(value),
            parent=row,
            primary=preferences.theme == theme,
            width=76,
        ).pack(side="right", padx=(4, 0))
    panel.rule()
    panel.text("Diagnostics", heading=True)
    check_row = panel.row()
    copy = ctk.CTkFrame(check_row, fg_color="transparent")
    copy.pack(side="left")
    panel.label("Automatic connection checks", parent=copy).pack(anchor="w")
    panel.label("Periodically check proxy reachability.", parent=copy, muted=True).pack(
        anchor="w"
    )

    def toggle(enabled):
        preferences.auto_checks = enabled
        selector.configure(state="normal" if enabled else "disabled")
        if not enabled:
            panel.close_choices()
        ui.auto_preferences_changed()

    switch = panel.switch(check_row, preferences.auto_checks, toggle)
    row = panel.row()
    panel.label("Check interval", parent=row).pack(side="left")

    def select(value):
        panel.close_choices()
        if value != preferences.interval:
            preferences.interval = value
            selector.configure(text=value + "  ▾")
            ui.auto_preferences_changed()

    def show_choices():
        if panel.choices:
            panel.close_choices()
            return
        # Overlay the explanatory text without resizing the visible popup.
        choices = ctk.CTkFrame(panel.frame, fg_color=panel.palette["emphasis"])
        choices.grid_columnconfigure((0, 1), weight=1, uniform="interval")
        panel.choices = choices
        insert_at = panel.controls.index(selector) + 1
        for index, value in enumerate(INTERVALS):
            button = panel.button(
                value,
                lambda item=value: select(item),
                parent=choices,
                primary=value == preferences.interval,
                height=26,
            )
            button.grid(row=index // 2, column=index % 2, sticky="ew", padx=4, pady=1)
            panel.choice_buttons.append(button)
        del panel.controls[-len(panel.choice_buttons) :]
        panel.controls[insert_at:insert_at] = panel.choice_buttons
        choices.place(in_=row, rely=1, relwidth=1, y=2)

    selector = panel.button(
        preferences.interval + "  ▾",
        show_choices,
        parent=row,
        state="normal" if preferences.auto_checks else "disabled",
    )
    selector.pack(side="right")
    panel.interval_selector = selector
    panel.automatic_switch = switch
    panel.text(
        "Automatic checks use the configured demo proxy.\nThe demo never opens a network connection."
        if ui.preview
        else "Checks send CONNECT for example.com to the\nproxy without credentials or direct fallback.",
        muted=True,
    )
    panel.rule()
    panel.text("Startup", heading=True)
    startup_row = panel.row()
    startup_copy = ctk.CTkFrame(startup_row, fg_color="transparent")
    startup_copy.pack(side="left")
    panel.label("Launch at Windows startup", parent=startup_copy).pack(anchor="w")
    panel.label(
        "Start minimized to the system tray.", parent=startup_copy, muted=True
    ).pack(anchor="w")

    if ui.startup:
        startup_controls(panel, startup_row, ui.startup)
    else:

        def toggle_startup(enabled):
            preferences.launch_at_startup = enabled

        panel.startup_switch = panel.switch(
            startup_row,
            preferences.launch_at_startup,
            toggle_startup,
            enabled=ui.preview,
        )
    separator = panel.rule()
    if not ui.preview:
        preference_feedback(panel, ui, separator)
    panel.footer(("Done", ui.close_panel, True))


def preference_feedback(panel, ui, separator):
    row = ctk.CTkFrame(panel.frame, fg_color="transparent")
    panel.preference_message = panel.label("", parent=row, muted=True)
    retry = panel.button(
        "Retry save", ui.save_preferences, parent=row, state="disabled", width=100
    )

    def render(message):
        if panel.preference_message.cget("text") == message:
            return
        panel.preference_message.configure(text=message)
        if message:
            row.pack(before=separator, fill="x", pady=3)
            panel.preference_message.pack(anchor="w")
            retry.configure(state="normal")
            retry.pack(anchor="w", pady=(4, 0))
        else:
            retry.configure(state="disabled")
            if panel.index >= 0 and panel.controls[panel.index] is retry:
                panel.focus_step(1)
            row.pack_forget()

    panel.show_preference_feedback = render
    render(ui.preference_message)


def startup_controls(panel, row, registration):
    initial = registration.read()
    state = None

    def change(enabled):
        render(registration.set_enabled(enabled, state))

    panel.startup_switch = panel.switch(row, initial.active, change)
    feedback = panel.text(initial.message, muted=True)
    remove = panel.button(
        "Remove startup entry", lambda: change(False), parent=panel.frame, width=165
    )

    def render(observed):
        nonlocal state
        previous = state
        state = observed
        switch = panel.startup_switch
        # A rejected click can leave the switch out of sync even if the
        # registry observation is equal to the previous one.
        if bool(switch.get()) != state.active:
            if state.active:
                switch.select()
            else:
                switch.deselect()
        if previous is None or previous.can_enable != state.can_enable:
            switch.configure(state="normal" if state.can_enable else "disabled")
        if previous is not None and previous.message != state.message:
            feedback.configure(text=state.message)
        inactive = state.registered and not state.active
        if (
            previous is None
            or (previous.registered and not previous.active) != inactive
        ):
            remove.configure(state="normal" if inactive else "disabled")
            if inactive:
                remove.pack(fill="x", pady=3)
            else:
                remove.pack_forget()

    panel.show_startup_state = render
    render(initial)


def about(panel, ui):
    theme = ui.preferences.theme
    path = ASSETS / "tray" / theme / "connected.ico"
    with Image.open(path) as source:
        logo = ctk.CTkImage(source.ico.getimage((64, 64)).copy(), size=(54, 54))
    mark = ImageLabel(panel.frame, image=logo, text="")
    mark.pack(pady=(14, 3))
    title = panel.text("ProxyToggle", heading=True, center=True)
    panel.drag.bind(mark, title)
    panel.text(
        f"Version v{APP_VERSION}",
        muted=True,
        center=True,
    )
    panel.text("Simple control over your Windows proxy.", center=True)
    panel.rule()
    for label, text in (
        ("Platform", "Windows x64"),
        ("Distribution", "Portable"),
        ("License", "MIT"),
    ):
        row = panel.row()
        panel.label(label, parent=row, muted=True).pack(side="left")
        panel.label(text, parent=row).pack(side="right")
    panel.rule()
    repository = "https://github.com/slicendicex/proxy-toggle"
    feedback = panel.label("", muted=True)

    def open_link(label, url):
        if ui.preview:
            feedback.configure(text=f"{label}: demo link.")
        else:
            try:
                os.startfile(url)
            except OSError:
                feedback.configure(text="Could not open the browser.")
        if feedback.cget("text"):
            feedback.pack(pady=2, before=separator)

    for label, icon, url in (
        ("Source code", "globe", repository),
        ("Report an issue", "bug", repository + "/issues"),
        ("Releases", "package", repository + "/releases"),
    ):
        panel.button(
            label,
            lambda name=label, target=url: open_link(name, target),
            icon=icon,
        )
    panel.button(
        "Third-party licenses", lambda: ui.open_panel("licenses"), icon="file-text"
    )
    separator = panel.rule()
    panel.footer(("Close", ui.close_panel, True))
