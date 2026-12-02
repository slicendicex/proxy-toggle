"""WinINet adapter for the current user's default LAN proxy."""

import ctypes
import sys
from ctypes import wintypes

from proxy_toggle.core.proxy import ProxyError, ProxyState

_OPTION_REFRESH = 37
_OPTION_PER_CONNECTION = 75
_OPTION_PROXY_SETTINGS_CHANGED = 95

_PER_CONN_FLAGS = 1
_PER_CONN_PROXY_SERVER = 2
_PER_CONN_PROXY_BYPASS = 3
_PER_CONN_AUTOCONFIG_URL = 4
_PER_CONN_FLAGS_UI = 10

_TYPE_PROXY = 0x02
_TYPE_AUTO_PROXY_URL = 0x04
_TYPE_AUTO_DETECT = 0x08
_USER_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


class _OptionValue(ctypes.Union):
    _fields_ = [
        ("number", wintypes.DWORD),
        ("string", ctypes.c_void_p),
        ("file_time", wintypes.FILETIME),
    ]


class _Option(ctypes.Structure):
    _fields_ = [("option", wintypes.DWORD), ("value", _OptionValue)]


class _OptionList(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("connection", wintypes.LPWSTR),
        ("count", wintypes.DWORD),
        ("option_error", wintypes.DWORD),
        ("options", ctypes.POINTER(_Option)),
    ]


def _require_per_user_proxy() -> None:
    import winreg

    path = r"Software\Policies\Microsoft\Windows\CurrentVersion\Internet Settings"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            value, kind = winreg.QueryValueEx(key, "ProxySettingsPerUser")
    except FileNotFoundError:
        return
    except OSError as error:
        raise ProxyError("Could not read the Windows proxy scope policy.") from error
    if kind != winreg.REG_DWORD or value != 1:
        raise ProxyError("Windows proxy scope policy must allow per-user settings.")


def _read_saved_proxy_flag() -> bool | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _USER_SETTINGS) as key:
            value, kind = winreg.QueryValueEx(key, "ProxyEnable")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ProxyError(
            "Could not read the saved Windows manual proxy flag."
        ) from error
    if kind != winreg.REG_DWORD:
        raise ProxyError("The saved Windows manual proxy flag has an unexpected type.")
    return bool(value)


class WinInetProxyAdapter:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ProxyError("The Windows proxy adapter requires native Windows.")
        try:
            wininet = ctypes.WinDLL("wininet.dll", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
        except OSError as error:
            raise ProxyError("Could not load the Windows proxy APIs.") from error

        self._query = wininet.InternetQueryOptionW
        self._query.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
        )
        self._query.restype = wintypes.BOOL
        self._set = wininet.InternetSetOptionW
        self._set.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        self._set.restype = wintypes.BOOL
        self._free = kernel32.GlobalFree
        self._free.argtypes = (ctypes.c_void_p,)
        self._free.restype = ctypes.c_void_p

    def read_state(self) -> ProxyState:
        _require_per_user_proxy()
        flags, (server, bypass, pac_url) = self._read_current_options(
            _PER_CONN_PROXY_SERVER, _PER_CONN_PROXY_BYPASS, _PER_CONN_AUTOCONFIG_URL
        )
        return ProxyState(
            enabled=bool(flags & _TYPE_PROXY),
            server=server,
            bypass=bypass,
            pac_url=pac_url,
            pac_enabled=bool(flags & _TYPE_AUTO_PROXY_URL),
            auto_detect=bool(flags & _TYPE_AUTO_DETECT),
            other_flags=flags
            & ~(_TYPE_PROXY | _TYPE_AUTO_PROXY_URL | _TYPE_AUTO_DETECT),
        )

    def write_enabled(self, enabled: bool) -> None:
        _require_per_user_proxy()
        if enabled:
            flags, (server,) = self._read_current_options(_PER_CONN_PROXY_SERVER)
            if not server.strip():
                raise ProxyError(
                    "Configure a manual proxy address in Windows before enabling it."
                )
        else:
            flags, _ = self._read_current_options()

        options = (_Option * 1)()
        options[0].option = _PER_CONN_FLAGS
        options[0].value.number = (
            flags | _TYPE_PROXY if enabled else flags & ~_TYPE_PROXY
        )
        option_list = self._option_list(options)
        if not self._set(
            None,
            _OPTION_PER_CONNECTION,
            ctypes.byref(option_list),
            ctypes.sizeof(option_list),
        ):
            code = ctypes.get_last_error()
            raise ProxyError(
                f"Could not set the manual proxy flag (Windows error {code})."
            )

    def notify_changed(self) -> None:
        errors = []
        for option, action in (
            (_OPTION_PROXY_SETTINGS_CHANGED, "notify WinINet"),
            (_OPTION_REFRESH, "refresh WinINet"),
        ):
            if not self._set(None, option, None, 0):
                code = ctypes.get_last_error()
                errors.append(f"Could not {action} (Windows error {code}).")
        if errors:
            raise ProxyError(" ".join(errors))

    def _read_current_options(self, *string_options: int) -> tuple[int, list[str]]:
        flags, strings = self._read_flags_and_strings(*string_options)
        saved = _read_saved_proxy_flag()
        if saved is None or saved == bool(flags & _TYPE_PROXY):
            return flags, strings

        # A long-running process may still have an older WinINet snapshot.
        if not self._set(None, _OPTION_REFRESH, None, 0):
            code = ctypes.get_last_error()
            raise ProxyError(
                f"Could not reload Windows proxy options (Windows error {code})."
            )
        flags, strings = self._read_flags_and_strings(*string_options)
        saved = _read_saved_proxy_flag()
        if saved is not None and saved != bool(flags & _TYPE_PROXY):
            raise ProxyError(
                "WinINet and the saved Windows manual proxy flag disagree."
            )
        return flags, strings

    def _read_flags_and_strings(self, *string_options: int) -> tuple[int, list[str]]:
        options = (_Option * (1 + len(string_options)))()
        options[0].option = _PER_CONN_FLAGS_UI
        for entry, option in zip(options[1:], string_options, strict=True):
            entry.option = option

        read_error = None
        try:
            self._query_options(options)
            strings = [
                ctypes.wstring_at(entry.value.string) if entry.value.string else ""
                for entry in options[1:]
            ]
        except BaseException as error:
            read_error = error
            raise
        finally:
            try:
                self._free_strings(options[1:])
            except ProxyError as error:
                if read_error is None:
                    raise
                read_error.add_note(str(error))
        return options[0].value.number, strings

    @staticmethod
    def _option_list(options: ctypes.Array[_Option]) -> _OptionList:
        return _OptionList(ctypes.sizeof(_OptionList), None, len(options), 0, options)

    def _query_options(self, options: ctypes.Array[_Option]) -> None:
        option_list = self._option_list(options)
        size = wintypes.DWORD(ctypes.sizeof(option_list))
        if not self._query(
            None, _OPTION_PER_CONNECTION, ctypes.byref(option_list), ctypes.byref(size)
        ):
            code = ctypes.get_last_error()
            raise ProxyError(
                f"Could not read Windows proxy options (Windows error {code})."
            )

    def _free_strings(self, options: list[_Option]) -> None:
        errors = []
        for option in options:
            address = option.value.string
            if address and self._free(address):
                errors.append(ctypes.get_last_error())
        if errors:
            codes = ", ".join(map(str, errors))
            raise ProxyError(
                f"Could not release Windows proxy option buffers (errors {codes})."
            )
