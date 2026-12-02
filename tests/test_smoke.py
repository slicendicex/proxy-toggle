from importlib import import_module

import pytest


@pytest.mark.parametrize(
    "package",
    [
        "proxy_toggle",
        "proxy_toggle.cli",
        "proxy_toggle.core",
        "proxy_toggle.diagnostics",
        "proxy_toggle.ui",
        "proxy_toggle.windows",
    ],
)
def test_package_import(package: str) -> None:
    assert import_module(package).__name__ == package
