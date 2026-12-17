import gc
import sys
import weakref

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Tk")


def test_closed_window_owns_only_its_bindings_timers_and_image_subscriptions():
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    import customtkinter as ctk
    from customtkinter.windows.widgets.scaling import ScalingTracker
    from PIL import Image

    from proxy_toggle.ui.windows import (
        FramelessWindow,
        HiddenRoot,
        ImageLabel,
        MenuButton,
    )

    root = HiddenRoot()
    root.withdraw()
    image = ctk.CTkImage(Image.new("RGBA", (16, 16)), size=(16, 16))
    survivor = MenuButton(root, image=image)
    root.bind_all("<Button-1>", lambda _: None, add=True)
    binding = root.tk.call("bind", "all", "<Button-1>")
    unrelated_job = root.after(10000, lambda: None)
    retired = []
    all_owned = set()

    try:
        for _ in range(8):
            host = FramelessWindow(root)
            host.withdraw()
            label = ImageLabel(host, image=image)
            button = MenuButton(host, image=image)
            button._on_enter()
            button._on_release()  # Exercise the real delayed CTk button animation.
            host.after(1000, lambda: pytest.fail("closed window timer fired"))
            jobs = host._timers | button._timers
            assert len(jobs) >= 3
            all_owned.update(jobs)
            retired.extend((weakref.ref(host), weakref.ref(label), weakref.ref(button)))
            assert host in ScalingTracker.window_dpi_scaling_dict
            assert len(image._configure_callback_list) == 3
            host.destroy()
            assert host not in ScalingTracker.window_dpi_scaling_dict
            assert host not in ScalingTracker.window_widgets_dict
        del host, button, label
        gc.collect()
        assert all(target() is None for target in retired)
        assert image._configure_callback_list == [survivor._update_image]
        assert root.tk.call("bind", "all", "<Button-1>") == binding
        remaining = set(root.tk.splitlist(root.tk.call("after", "info")))
        assert unrelated_job in remaining
        assert all_owned.isdisjoint(remaining)
    finally:
        root.destroy()


def test_closed_secondary_panels_release_resources_after_collection():
    pytest.importorskip("customtkinter")
    pytest.importorskip("PIL")
    from unittest.mock import Mock

    from proxy_toggle.ui.popup import TrayPopup
    from proxy_toggle.ui.preview import PreviewServices
    from proxy_toggle.ui.session import GuiPreferences
    from proxy_toggle.ui.windows import HiddenRoot

    root = HiddenRoot()
    root.withdraw()
    popup = TrayPopup(root, GuiPreferences(), PreviewServices(), Mock(), preview=True)
    retired = []

    def images():
        return set(root.tk.splitlist(root.tk.call("image", "names")))

    def shared_callbacks():
        return sum(
            len(image._configure_callback_list) for image in popup.images.values()
        )

    try:
        popup.show((490, 510), interactive=False)
        # About-only icons first populate CTk's shared PhotoImage cache on use.
        theme = popup.preferences.theme
        for icon in ("bug", "package", "file-text"):
            popup.images[theme, icon].create_scaled_photo_image(
                popup.panel._get_widget_scaling(), theme
            )
        before_images = images()
        before_callbacks = shared_callbacks()
        for name in ("windows_proxy", "settings", "about") * 4:
            popup.open_panel(name)
            retired.extend((weakref.ref(popup.detail), weakref.ref(popup.detail.host)))
            popup.close_panel()
        gc.collect()
        assert all(target() is None for target in retired)
        assert images() == before_images
        assert shared_callbacks() == before_callbacks
        for job in root.tk.splitlist(root.tk.call("after", "info")):
            script = root.tk.splitlist(root.tk.call("after", "info", job))[0]
            assert root.tk.call("info", "commands", script)
    finally:
        popup.close()
        root.destroy()
