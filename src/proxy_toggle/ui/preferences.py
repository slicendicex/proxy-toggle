"""Local, atomic storage for the three non-sensitive GUI preferences."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from proxy_toggle.ui.design import INTERVALS
from proxy_toggle.ui.session import GuiPreferences


def local_preferences() -> "PreferenceStore":
    base = os.environ.get("LOCALAPPDATA")
    folder = (
        Path(base)
        if base and Path(base).is_absolute()
        else Path.home() / "AppData" / "Local"
    )
    return PreferenceStore(folder / "ProxyToggle" / "settings.json")


class PreferenceStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> GuiPreferences:
        preferences = GuiPreferences()
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                return preferences
            data = json.loads(raw)
        except OSError, ValueError, RecursionError:
            return preferences
        if not isinstance(data, dict):
            return preferences
        if data.get("theme") in ("dark", "light"):
            preferences.theme = data["theme"]
        if type(data.get("auto_checks")) is bool:
            preferences.auto_checks = data["auto_checks"]
        seconds = data.get("interval_seconds")
        for label, interval in INTERVALS.items():
            if type(seconds) is int and seconds == interval:
                preferences.interval = label
        return preferences

    def save(self, preferences: GuiPreferences) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(
                    {
                        "theme": preferences.theme,
                        "auto_checks": preferences.auto_checks,
                        "interval_seconds": INTERVALS[preferences.interval],
                    },
                    stream,
                )
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self.path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
