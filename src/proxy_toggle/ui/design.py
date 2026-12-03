"""Approved Layer 05 design tokens and asset paths."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
WIDTH, HEIGHT = 252, 344
FONT = "Segoe UI"
INSET = 11
CORNER_RADIUS = 9
RULE_Y = (37, 122, 268)
ROW_Y = (132, 164, 196, 228, 274, 304)
ROW_WIDTH, ROW_HEIGHT = WIDTH - 2 * INSET, 30
ICON_SIZE = 16
PALETTES = {
    "light": dict(
        bg="#fafafa",
        surround="#eeeeee",
        fg="#202020",
        muted="#525252",
        border="#d9d9d9",
        emphasis="#eaeaea",
        hover="#dfdfdf",
        active="#08784a",
    ),
    "dark": dict(
        bg="#202020",
        surround="#151515",
        fg="#ededed",
        muted="#cccccc",
        border="#414141",
        emphasis="#303030",
        hover="#393939",
        active="#2bc785",
    ),
}
MAIN_ROWS = (
    ("toggle", "Disable proxy", "power"),
    ("diagnostics", "Check connection", "refresh-cw"),
    ("windows_proxy", "Windows proxy settings", "globe"),
    ("settings", "Settings", "settings"),
    ("about", "About", "info"),
    ("exit", "Exit", "log-out"),
)
ICONS = tuple(icon for _, _, icon in MAIN_ROWS)
STATUS_COLORS = {
    "light": dict(
        connected="#08764c",
        unchecked="#195baa",
        warning="#855b00",
        error="#b82738",
        off="#576171",
    ),
    "dark": dict(
        connected="#38c485",
        unchecked="#65aaff",
        warning="#f2b637",
        error="#ff656a",
        off="#a3a8b2",
    ),
}
VERSION = "v1.0"
ABOUT_VERSION = "1.0.0"
try:
    APP_VERSION = version("proxy-toggle")
except PackageNotFoundError:
    APP_VERSION = "Unavailable"
INTERVALS = {"30 seconds": 30, "1 minute": 60, "5 minutes": 300, "15 minutes": 900}


def icon_path(theme, name):
    return ASSETS / "png" / f"{theme}-{name}.png"
