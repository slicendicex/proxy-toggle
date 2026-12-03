"""Current-user Run registration. Explorer approval is observed read-only."""

import sys
import winreg
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import gettempdir

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVAL = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
NAME = "ProxyToggle"


def _windowed_exe(path: Path) -> bool:
    with path.open("rb") as stream:
        head = stream.read(64)
        if len(head) != 64 or head[:2] != b"MZ":
            return False
        stream.seek(int.from_bytes(head[60:64], "little"))
        pe = stream.read(94)
        # PE signature, PE32/PE32+ optional header and Windows GUI subsystem.
        return (
            len(pe) == 94
            and pe[:4] == b"PE\0\0"
            and pe[24:26] in (b"\x0b\x01", b"\x0b\x02")
            and pe[92:94] == b"\x02\0"
        )


def portable_command(runtime=sys) -> str | None:
    if not getattr(runtime, "frozen", False):
        return None
    try:
        candidate = Path(runtime.executable)
        if not candidate.is_absolute() or candidate.suffix.lower() != ".exe":
            return None
        candidate = candidate.resolve(strict=True)
        unpacked = getattr(runtime, "_MEIPASS", None)
        if (
            candidate.suffix.lower() != ".exe"
            or candidate.is_relative_to(Path(gettempdir()).resolve())
            or (unpacked and candidate.is_relative_to(Path(unpacked).resolve()))
            or candidate.stem.lower().startswith("python")
            or '"' in str(candidate)
            or not _windowed_exe(candidate)
        ):
            return None
    except OSError, ValueError, RuntimeError:
        return None
    command = f'"{candidate}" --startup'
    return command if len(command.encode("utf-16-le")) <= 520 else None


@dataclass(frozen=True, slots=True)
class StartupState:
    registered: bool
    active: bool
    can_enable: bool
    message: str = ""
    entry: tuple | None = field(default=None, repr=False)


class StartupRegistration:
    def __init__(self, registry=winreg, command=portable_command):
        self.registry, self.command = registry, command

    def _read(self, path):
        registry = self.registry
        try:
            with registry.OpenKey(
                registry.HKEY_CURRENT_USER,
                path,
                0,
                registry.KEY_QUERY_VALUE | registry.KEY_WOW64_64KEY,
            ) as key:
                return registry.QueryValueEx(key, NAME)
        except FileNotFoundError:
            return None

    def _approval(self):
        approval = "allowed"
        for path in (APPROVAL, APPROVAL + "32"):
            state = self._read(path)
            if state is None:
                continue
            data, kind = state
            if (
                kind == self.registry.REG_BINARY
                and isinstance(data, bytes)
                and len(data) == 12
            ):
                if data[0] in (2, 6) and not any(data[1:]):
                    continue
                if data[0] in (3, 7) and not any(data[1:4]):
                    return "disabled"
            approval = "unknown"
        return approval

    def read(self) -> StartupState:
        entry = None
        try:
            entry = self._read(RUN)
            approval = self._approval()
        except OSError:
            return StartupState(
                entry is not None,
                False,
                False,
                "Could not read Windows startup.",
                entry,
            )
        command = self.command()
        matches = command is not None and entry == (command, self.registry.REG_SZ)
        if approval != "allowed":
            message = (
                "Disabled in Windows Startup Apps."
                if approval == "disabled"
                else "Windows startup approval is unknown."
            )
            return StartupState(entry is not None, False, False, message, entry)
        if entry is not None and not matches:
            return StartupState(
                True,
                False,
                command is not None,
                "Startup entry points to another build.",
                entry,
            )
        message = "" if command else "Requires a windowed portable EXE."
        return StartupState(matches, matches, command is not None, message, entry)

    def set_enabled(self, enabled: bool, shown: StartupState) -> StartupState:
        current = self.read()
        if (
            current.entry != shown.entry
            or current.active != shown.active
            or (enabled and (not current.can_enable or not shown.can_enable))
        ):
            return current
        registry = self.registry
        access = registry.KEY_SET_VALUE | registry.KEY_WOW64_64KEY
        try:
            if enabled and not current.active:
                command = self.command()
                if command is None:
                    return self.read()
                with registry.CreateKeyEx(
                    registry.HKEY_CURRENT_USER, RUN, 0, access
                ) as key:
                    registry.SetValueEx(key, NAME, 0, registry.REG_SZ, command)
            elif not enabled and current.registered:
                with registry.OpenKey(
                    registry.HKEY_CURRENT_USER, RUN, 0, access
                ) as key:
                    registry.DeleteValue(key, NAME)
        except FileNotFoundError:
            if not enabled:
                return self.read()
            return StartupState(
                current.registered,
                current.active,
                current.can_enable,
                "Could not update Windows startup.",
                current.entry,
            )
        except OSError:
            observed = self.read()
            return StartupState(
                observed.registered,
                observed.active,
                observed.can_enable,
                "Could not update Windows startup.",
                observed.entry,
            )
        return self.read()
