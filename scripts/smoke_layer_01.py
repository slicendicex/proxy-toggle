"""Exercise live per-user LAN proxy settings and restore the original flag."""

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import patch

from proxy_toggle.core.proxy import ProxyManager, ProxyState
from proxy_toggle.windows.wininet import WinInetProxyAdapter


def report(result: str, message: str) -> None:
    print(f"{result} {message}", flush=True)


def run_step(
    label: str,
    action: Callable[[], ProxyState],
    manager: ProxyManager,
    expected: ProxyState,
) -> bool:
    try:
        returned = action()
        observed = manager.read_state()
    except Exception, KeyboardInterrupt:
        report("FAIL", f"{label}. The operation or readback failed.")
        return False

    if returned.enabled != expected.enabled or observed.enabled != expected.enabled:
        report("FAIL", f"{label}. Manual proxy flag did not match.")
        return False
    if returned != expected or observed != expected:
        report("FAIL", f"{label}. Another proxy setting changed.")
        return False
    report("PASS", f"{label}. Manual flag verified and other settings match.")
    return True


def verify_restoration(
    manager: ProxyManager, original: ProxyState, restore: Callable[[], ProxyState]
) -> bool:
    try:
        restore()
    except Exception, KeyboardInterrupt:
        report("FAIL", "Restore action. The manager could not confirm success.")
        action_ok = False
    else:
        report("PASS", "Restore action.")
        action_ok = True

    try:
        observed = manager.read_state()
    except Exception, KeyboardInterrupt:
        report("FAIL", "Restoration readback. Could not read current settings.")
        return False

    flag_ok = observed.enabled == original.enabled
    settings_ok = replace(observed, enabled=original.enabled) == original
    report(
        "PASS" if flag_ok else "FAIL", "Restoration readback of original manual flag."
    )
    report("PASS" if settings_ok else "FAIL", "Restoration readback of other settings.")
    return action_ok and flag_ok and settings_ok


def main() -> int:
    try:
        adapter = WinInetProxyAdapter()
        manager = ProxyManager(adapter)
        original = manager.read_state()
    except Exception, KeyboardInterrupt:
        report(
            "FAIL",
            "Capture original configuration. Could not read per-user LAN settings.",
        )
        return 1

    original_flag = "on" if original.enabled else "off"
    report(
        "PASS",
        f"Capture original configuration in memory. Original manual flag is {original_flag}.",
    )
    if not original.server.strip():
        report(
            "SKIP",
            "Live steps. A saved manual proxy server is required for enable testing.",
        )
        return 2

    original_action = manager.enable if original.enabled else manager.disable
    opposite_action = manager.disable if original.enabled else manager.enable
    opposite = replace(original, enabled=not original.enabled)
    original_label = "Enable" if original.enabled else "Disable"
    opposite_label = "Disable" if original.enabled else "Enable"
    steps = (
        (opposite_label, opposite_action, opposite, False),
        (f"Repeat {opposite_label.lower()}", opposite_action, opposite, True),
        (original_label, original_action, original, False),
        (f"Repeat {original_label.lower()}", original_action, original, True),
        ("Toggle", manager.toggle, opposite, False),
    )

    tests_ok = True
    try:
        for label, action, expected, repeat in steps:
            if not tests_ok:
                report("SKIP", f"{label}. An earlier step failed.")
                continue
            if repeat:
                # An idempotent call should neither write nor notify Windows.
                with (
                    patch.object(adapter, "write_enabled", side_effect=RuntimeError),
                    patch.object(adapter, "notify_changed", side_effect=RuntimeError),
                ):
                    tests_ok = run_step(label, action, manager, expected)
            else:
                tests_ok = run_step(label, action, manager, expected)
    except Exception, KeyboardInterrupt:
        report("FAIL", "Smoke sequence interrupted.")
        tests_ok = False
    finally:
        restored = verify_restoration(manager, original, original_action)

    if not restored:
        report(
            "FAIL",
            f"Recovery may be required. The original manual flag was {original_flag}.",
        )
        print(
            "Open the Proxy settings page with Start-Process 'ms-settings:network-proxy'."
        )
        return 1
    return 0 if tests_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
