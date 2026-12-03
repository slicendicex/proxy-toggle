"""Composition and event dispatch for the CustomTkinter tray."""

import gc
import logging
import os
import traceback

from proxy_toggle.core.proxy import ProxyManager
from proxy_toggle.ui.live_proxy import LiveProxyServices
from proxy_toggle.ui.popup import TrayPopup
from proxy_toggle.ui.preferences import local_preferences
from proxy_toggle.ui.session import GuiPreferences, GuiServices
from proxy_toggle.ui.verification import VerificationOperations
from proxy_toggle.ui.windows import HiddenRoot
from proxy_toggle.windows.gui_tray import GuiTray
from proxy_toggle.windows.startup import StartupRegistration
from proxy_toggle.windows.wininet import WinInetProxyAdapter

_LOG = logging.getLogger(__name__)


class GuiApplication:
    def __init__(
        self,
        tray: GuiTray,
        services: GuiServices,
        root,
        *,
        preferences=None,
        startup=None,
    ) -> None:
        self.tray = tray
        self.services = services
        self.live = services if isinstance(services, LiveProxyServices) else None
        self.root = root
        self._preview_exiting = False
        self.popup = TrayPopup(
            root,
            preferences.load() if preferences else GuiPreferences(),
            services,
            self.action,
            preview=self.live is None,
            store=preferences,
            startup=startup,
        )
        self.root.report_callback_exception = self.report_tk_error

    @property
    def exiting(self) -> bool:
        # Live GUI commands and the worker observe the same shutdown signal.
        return self.live.stopping if self.live else self._preview_exiting

    @staticmethod
    def report_tk_error(kind, _exception, _trace) -> None:
        _LOG.error("A GUI callback failed (%s).", kind.__name__)

    def show_status(self):
        state = self.services.connection()
        name = "ProxyToggle" if self.live else "ProxyToggle (preview)"
        self.tray.show_status(state.icon, f"{name} - {state.tooltip}")

    def drain(self):
        try:
            if self.live:
                if self.live.finish():
                    self.popup.schedule_checks(reset=False)
                    self.popup.sync_status()
                    self.show_status()
        except Exception as error:
            self.report_tk_error(type(error), error, error.__traceback__)
        # Cap each turn so a burst of clicks doesn't starve Tk.
        for _ in range(32):
            if self.exiting:
                return
            try:
                item = self.tray.next_event()
                if item is None:
                    break
                event, anchor = item
                if event == "activate":
                    self.popup.sync_status()
                    self.popup.tray_click(anchor, interactive=True)
                else:
                    if self.live:
                        self.live.refresh()
                    self.show_status()
                    self.popup.refresh_layout()
                    self.popup.refresh_startup()
            except Exception as error:
                self.report_tk_error(type(error), error, error.__traceback__)
        if not self.exiting:
            self.root.after(16, self.drain)

    def action(self, command, enabled=None, revision=0):
        if self.exiting:
            return
        if command == "exit":
            if self.live:
                self.live.begin_shutdown()
            else:
                self._preview_exiting = True
            self.root.quit()
            return
        if command == "windows_proxy" and self.live:
            try:
                os.startfile("ms-settings:network-proxy")
            except OSError:
                self.popup.open_panel("windows_proxy")
            else:
                self.popup.hide()
            return
        if command in ("settings", "about", "windows_proxy"):
            self.popup.open_panel(command)
            return
        if command == "toggle":
            if enabled is not None:
                self.services.request_proxy_enabled(enabled, revision)
                if not self.live:
                    self.popup.schedule_checks()
        elif command in ("diagnostics", "automatic_check"):
            if command == "automatic_check" and not self.popup.preferences.auto_checks:
                return
            if self.live:
                if command == "automatic_check":
                    self.live.request_check(automatic=True)
                elif self.live.checking:
                    self.live.cancel_check()
                else:
                    self.live.request_check()
            else:
                self.services.check_connection()
        else:
            raise ValueError("Unknown tray action.")
        self.popup.sync_status()
        self.show_status()

    def run(self):
        if self.live:
            self.live.refresh()
            self.popup.sync_status()
        self.show_status()
        self.root.after(0, self.drain)
        self.root.mainloop()


def run_gui(*, preview: bool = False) -> bool:
    def show(tray: GuiTray) -> None:
        root = HiddenRoot()
        application = services = None
        try:
            root.withdraw()
            if preview:
                from proxy_toggle.ui.preview import PreviewServices

                services = PreviewServices()
            else:
                manager = ProxyManager(WinInetProxyAdapter())
                services = LiveProxyServices(manager, VerificationOperations(manager))
            application = GuiApplication(
                tray,
                services,
                root,
                preferences=None if preview else local_preferences(),
                startup=None if preview else StartupRegistration(),
            )
            application.run()
        finally:
            if isinstance(services, LiveProxyServices):
                services.begin_shutdown()
            try:
                if application is not None:
                    application.popup.close()
            finally:
                try:
                    if isinstance(services, LiveProxyServices):
                        services.close()
                finally:
                    root.destroy()

    try:
        return GuiTray(show).run()
    except BaseException as error:
        # A caller can keep the traceback alive after shutdown. Release local
        # references in unwound GUI frames while retaining the error and stack.
        pending = [error]
        seen = set()
        while pending:
            failure = pending.pop()
            if id(failure) in seen:
                continue
            seen.add(id(failure))
            traceback.clear_frames(failure.__traceback__)
            for related in (failure.__cause__, failure.__context__):
                if related is not None:
                    pending.append(related)
            if isinstance(failure, BaseExceptionGroup):
                pending.extend(failure.exceptions)
        raise
    finally:
        # The destroyed widgets still reference tkapp through Python callback
        # cycles. Collect after show() has dropped its GUI references, on
        # the same thread that created Tcl and before Python finalization.
        gc.collect()
