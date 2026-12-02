import ctypes
import sys
from contextlib import nullcontext
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from proxy_toggle.core.proxy import (
    ProxyError,
    ProxyManager,
    ProxyState,
    ProxyUpdateError,
)
from proxy_toggle.windows import wininet


class FakeWinInet:
    def __init__(self) -> None:
        self.flags = 0x1D
        self.strings = {
            2: "proxy.example:8080",
            3: "<local>",
            4: "https://config.example/proxy.pac",
        }
        self.buffers = {}
        self.requests = []
        self.fail_query = False
        self.failed_sets = set()
        self.flags_to_clear = 0
        self.InternetQueryOptionW = Mock(side_effect=self.query)
        self.InternetSetOptionW = Mock(side_effect=self.set)
        self.GlobalFree = Mock(side_effect=self.free)

    @staticmethod
    def options(pointer, size):
        option_list = ctypes.cast(pointer, ctypes.POINTER(wininet._OptionList)).contents
        assert option_list.connection is None
        assert option_list.size == size == ctypes.sizeof(wininet._OptionList)
        return option_list.options[: option_list.count]

    def query(self, handle, option, pointer, size_pointer):
        assert handle is None
        assert option == 75
        size = ctypes.cast(size_pointer, ctypes.POINTER(wintypes.DWORD)).contents.value
        options = self.options(pointer, size)
        self.requests.append(("query", [entry.option for entry in options]))
        for entry in options:
            if entry.option == 10:
                entry.value.number = self.flags
            elif self.strings[entry.option] is not None:
                buffer = ctypes.create_unicode_buffer(self.strings[entry.option])
                self.buffers[ctypes.addressof(buffer)] = buffer
                entry.value.string = ctypes.addressof(buffer)
        return not self.fail_query

    def set(self, handle, option, pointer, size):
        assert handle is None
        if option == 75:
            (entry,) = self.options(pointer, size)
            assert entry.option == 1
            self.requests.append(("write", entry.value.number))
            if option not in self.failed_sets:
                self.flags = entry.value.number & ~self.flags_to_clear
        else:
            assert (pointer, size) == (None, 0)
            self.requests.append(("notify", option))
        return option not in self.failed_sets

    def free(self, pointer):
        del self.buffers[pointer]
        return None


@pytest.fixture
def native(monkeypatch: pytest.MonkeyPatch) -> FakeWinInet:
    fake = FakeWinInet()
    dlls = {"wininet.dll": fake, "kernel32.dll": fake}

    def load(name: str, *, use_last_error: bool):
        assert use_last_error
        return dlls[name]

    policy = SimpleNamespace(
        HKEY_LOCAL_MACHINE=object(),
        REG_DWORD=4,
        OpenKey=Mock(return_value=nullcontext(object())),
        QueryValueEx=Mock(return_value=(1, 4)),
    )
    monkeypatch.setitem(sys.modules, "winreg", policy)
    monkeypatch.setattr(wininet.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    return fake


def test_manager_changes_only_the_manual_flag_in_default_lan_options(
    native: FakeWinInet,
) -> None:
    manager = ProxyManager(wininet.WinInetProxyAdapter())
    assert manager.enable() == ProxyState(
        True,
        "proxy.example:8080",
        "<local>",
        "https://config.example/proxy.pac",
        True,
        True,
        other_flags=0x11,
    )
    assert native.flags == 0x1F
    assert native.requests == [
        ("query", [10, 2, 3, 4]),
        ("query", [10, 2]),
        ("write", 0x1F),
        ("notify", 95),
        ("notify", 37),
        ("query", [10, 2, 3, 4]),
    ]
    assert not manager.disable().enabled
    assert native.flags == 0x1D
    assert not native.buffers


def test_read_handles_absent_strings(native: FakeWinInet) -> None:
    native.flags = 1
    native.strings = {2: None, 3: None, 4: None}
    assert wininet.WinInetProxyAdapter().read_state() == ProxyState(
        False, "", "", "", False, False, other_flags=0x01
    )
    native.GlobalFree.assert_not_called()


@pytest.mark.parametrize("flag", [0x01, 0x10])
def test_readback_rejects_loss_of_a_non_manual_flag(
    native: FakeWinInet, flag: int
) -> None:
    native.flags_to_clear = flag
    with pytest.raises(ProxyUpdateError, match="Other proxy settings changed") as exc:
        ProxyManager(wininet.WinInetProxyAdapter()).enable()
    assert exc.value.observed_state is not None
    assert exc.value.observed_state.enabled
    assert exc.value.observed_state.other_flags == 0x11 & ~flag
    assert native.flags == 0x1F & ~flag


def test_query_failure_frees_allocated_strings(native: FakeWinInet) -> None:
    native.fail_query = True
    with pytest.raises(
        ProxyError, match=r"read Windows proxy options \(Windows error 5\)"
    ):
        wininet.WinInetProxyAdapter().read_state()
    assert native.GlobalFree.call_count == 3
    assert not native.buffers


def test_release_failure_reports_error_after_attempting_every_buffer(
    native: FakeWinInet,
) -> None:
    native.GlobalFree.side_effect = lambda pointer: pointer
    with pytest.raises(ProxyError, match="release Windows proxy option buffers"):
        wininet.WinInetProxyAdapter().read_state()
    assert native.GlobalFree.call_count == 3


def test_query_error_remains_primary_when_cleanup_fails(
    native: FakeWinInet, monkeypatch: pytest.MonkeyPatch
) -> None:
    native.fail_query = True
    native.GlobalFree.side_effect = lambda pointer: pointer
    codes = iter([5, 6, 6, 6])
    monkeypatch.setattr(ctypes, "get_last_error", lambda: next(codes))
    with pytest.raises(
        ProxyError, match=r"read Windows proxy options \(Windows error 5\)"
    ) as exc:
        wininet.WinInetProxyAdapter().read_state()
    assert native.GlobalFree.call_count == 3
    assert any(
        "release Windows proxy option buffers (errors 6, 6, 6)" in note
        for note in exc.value.__notes__
    )


def test_enable_rechecks_address_before_writing(native: FakeWinInet) -> None:
    def query(*args):
        if native.InternetQueryOptionW.call_count == 2:
            native.strings[2] = None
        return native.query(*args)

    native.InternetQueryOptionW.side_effect = query
    with pytest.raises(
        ProxyUpdateError, match="Configure a manual proxy address"
    ) as exc:
        ProxyManager(wininet.WinInetProxyAdapter()).enable()
    assert exc.value.observed_state is not None
    assert not exc.value.observed_state.enabled
    assert exc.value.observed_state.server == ""
    assert ("query", [10, 2]) in native.requests
    native.InternetSetOptionW.assert_not_called()
    assert not native.buffers


def test_write_checks_native_return_value(native: FakeWinInet) -> None:
    native.failed_sets = {75}
    with pytest.raises(
        ProxyError, match=r"set the manual proxy flag \(Windows error 5\)"
    ):
        wininet.WinInetProxyAdapter().write_enabled(True)
    assert native.flags == 0x1D


def test_both_notifications_are_attempted_and_checked(native: FakeWinInet) -> None:
    native.failed_sets = {37, 95}
    with pytest.raises(ProxyError, match=r"notify WinINet .* refresh WinINet"):
        wininet.WinInetProxyAdapter().notify_changed()
    assert native.requests == [("notify", 95), ("notify", 37)]


@pytest.mark.parametrize("policy", [(0, 4), ("1", 1)])
def test_machine_wide_or_malformed_policy_blocks_writes(
    native: FakeWinInet, policy
) -> None:
    registry = sys.modules["winreg"]
    registry.QueryValueEx.return_value = policy
    with pytest.raises(ProxyError, match="policy must allow per-user settings"):
        wininet.WinInetProxyAdapter().write_enabled(True)
    registry.OpenKey.assert_called_once_with(
        registry.HKEY_LOCAL_MACHINE,
        r"Software\Policies\Microsoft\Windows\CurrentVersion\Internet Settings",
    )
    assert registry.QueryValueEx.call_args.args[1] == "ProxySettingsPerUser"
    assert native.requests == []


def test_absent_policy_uses_default_per_user_scope(native: FakeWinInet) -> None:
    sys.modules["winreg"].OpenKey.side_effect = FileNotFoundError
    assert not wininet.WinInetProxyAdapter().read_state().enabled
    assert native.requests == [("query", [10, 2, 3, 4])]


def test_unreadable_policy_blocks_writes(native: FakeWinInet) -> None:
    sys.modules["winreg"].OpenKey.side_effect = PermissionError
    with pytest.raises(
        ProxyError, match="Could not read the Windows proxy scope policy"
    ):
        wininet.WinInetProxyAdapter().write_enabled(True)
    assert native.requests == []
