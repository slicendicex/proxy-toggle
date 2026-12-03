"""Per-user generic Windows credentials and native credential prompts."""

import ctypes as ct
import sys
from collections.abc import Callable
from contextlib import contextmanager
from ctypes import wintypes as w

from proxy_toggle.diagnostics.auth import (
    AuthenticationPolicy,
    BasicCredentials,
    CredentialError,
    CredentialStore,
)
from proxy_toggle.diagnostics.probe import Endpoint

_GENERIC = 1
_LOCAL_MACHINE = 2  # Persist for this user on this machine, without roaming.
_NOT_FOUND = 1168
_CANCELED = 1223
_MAX_BLOB_BYTES = 2560
_CAPTION = "ProxyToggle"


class _Credential(ct.Structure):
    _fields_ = [
        ("flags", w.DWORD),
        ("type", w.DWORD),
        ("target", w.LPWSTR),
        ("comment", w.LPWSTR),
        ("last_written", w.FILETIME),
        ("blob_size", w.DWORD),
        ("blob", ct.c_void_p),
        ("persist", w.DWORD),
        ("attribute_count", w.DWORD),
        ("attributes", ct.c_void_p),
        ("alias", w.LPWSTR),
        ("username", w.LPWSTR),
    ]


class _PromptInfo(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("parent", w.HWND),
        ("message", w.LPCWSTR),
        ("caption", w.LPCWSTR),
        ("banner", w.HBITMAP),
    ]


def _load(dll: str):
    if sys.platform != "win32":
        raise CredentialError("Proxy credentials require Windows.")
    try:
        return ct.WinDLL(dll, use_last_error=True)
    except OSError:
        raise CredentialError("Could not load Windows credential services.") from None


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _target(proxy: Endpoint) -> str:
    return f"ProxyToggle:proxy:{proxy.proxy_url}"


class WindowsCredentialStore:
    def __init__(self) -> None:
        advapi = _load("advapi32")
        pointer = ct.POINTER(_Credential)
        self._read = _bind(
            advapi,
            "CredReadW",
            w.BOOL,
            w.LPCWSTR,
            w.DWORD,
            w.DWORD,
            ct.POINTER(pointer),
        )
        self._save = _bind(advapi, "CredWriteW", w.BOOL, pointer, w.DWORD)
        self._delete = _bind(advapi, "CredDeleteW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD)
        self._free = _bind(advapi, "CredFree", None, ct.c_void_p)

    @contextmanager
    def _entry(self, proxy: Endpoint):
        native = ct.POINTER(_Credential)()
        if not self._read(_target(proxy), _GENERIC, 0, ct.byref(native)):
            if ct.get_last_error() == _NOT_FOUND:
                yield None
                return
            raise CredentialError("Could not read saved proxy credentials.")
        try:
            item = native.contents
            if (
                item.type != _GENERIC
                or item.target != _target(proxy)
                or item.blob_size > _MAX_BLOB_BYTES
                or item.blob_size % 2
                or (item.blob_size and not item.blob)
            ):
                raise CredentialError("The saved proxy credential is invalid.")
            yield item
        finally:
            if (
                native
                and native.contents.blob
                and native.contents.blob_size <= _MAX_BLOB_BYTES
            ):
                ct.memset(native.contents.blob, 0, native.contents.blob_size)
            self._free(native)

    @staticmethod
    def _version(item: _Credential) -> int:
        return (
            item.last_written.dwHighDateTime << 32
        ) | item.last_written.dwLowDateTime

    def version(self, proxy: Endpoint) -> int | None:
        """Check presence and change time without decoding the password."""
        with self._entry(proxy) as item:
            return None if item is None else self._version(item)

    def read_versioned(
        self, proxy: Endpoint
    ) -> tuple[int | None, BasicCredentials | None]:
        with self._entry(proxy) as item:
            if item is None:
                return None, None
            password = (
                ct.wstring_at(item.blob, item.blob_size // 2) if item.blob_size else ""
            )
            return self._version(item), BasicCredentials(item.username or "", password)

    def read(self, proxy: Endpoint) -> BasicCredentials | None:
        return self.read_versioned(proxy)[1]

    def save(self, proxy: Endpoint, credential: BasicCredentials) -> None:
        buffer = ct.create_unicode_buffer(credential.password)
        try:
            size = ct.sizeof(buffer) - ct.sizeof(ct.c_wchar)
            if size > _MAX_BLOB_BYTES or len(credential.username) > 513:
                raise CredentialError("The proxy credential is too long.")
            item = _Credential(
                type=_GENERIC,
                target=_target(proxy),
                username=credential.username,
                blob=ct.addressof(buffer) if size else None,
                blob_size=size,
                persist=_LOCAL_MACHINE,
            )
            if not self._save(ct.byref(item), 0):
                raise CredentialError("Could not save proxy credentials.")
        finally:
            ct.memset(buffer, 0, ct.sizeof(buffer))

    def delete(self, proxy: Endpoint) -> None:
        if (
            not self._delete(_target(proxy), _GENERIC, 0)
            and ct.get_last_error() != _NOT_FOUND
        ):
            raise CredentialError("Could not delete saved proxy credentials.")


class CredentialDialog:
    def __init__(
        self, endpoint: Callable[[], Endpoint | None], store: CredentialStore
    ) -> None:
        self._endpoint = endpoint
        self._store = store
        self._message = _bind(
            _load("user32"),
            "MessageBoxW",
            ct.c_int,
            w.HWND,
            w.LPCWSTR,
            w.LPCWSTR,
            w.UINT,
        )
        self._prompt = _bind(
            _load("credui"),
            "CredUIPromptForCredentialsW",
            w.DWORD,
            ct.POINTER(_PromptInfo),
            w.LPCWSTR,
            ct.c_void_p,
            w.DWORD,
            w.LPWSTR,
            w.ULONG,
            w.LPWSTR,
            w.ULONG,
            ct.POINTER(w.BOOL),
            w.DWORD,
        )

    def manage(self, parent: int | None, *, delete: bool) -> None:
        proxy = self._endpoint()
        if proxy is None:
            self._message(
                parent,
                "Configure a supported manual proxy in Windows first.",
                _CAPTION,
                0x40,
            )
            return
        try:
            if delete:
                if (
                    self._message(
                        parent,
                        f"Delete saved credentials for {proxy.proxy_url}?",
                        _CAPTION,
                        0x124,
                    )
                    == 6
                ):  # Yes/No, default No.
                    self._store.delete(proxy)
                    self._message(
                        parent, "Saved proxy credentials cleared.", _CAPTION, 0x40
                    )
            else:
                self._save_credentials(parent, proxy)
        except CredentialError:
            self._message(parent, "Could not update proxy credentials.", _CAPTION, 0x10)

    def _save_credentials(self, parent: int | None, proxy: Endpoint) -> None:
        # CredUI does not persist anything. Only our exact-target store writes.
        info = _PromptInfo(
            size=ct.sizeof(_PromptInfo),
            parent=parent,
            caption=_CAPTION,
            message=f"Save or replace Basic credentials for {proxy.proxy_url}.",
        )
        username = ct.create_unicode_buffer(514)
        password = ct.create_unicode_buffer(257)
        save = w.BOOL(False)
        try:
            status = self._prompt(
                ct.byref(info),
                _CAPTION,
                None,
                0,
                username,
                len(username),
                password,
                len(password),
                ct.byref(save),
                0x4008A,  # GENERIC_CREDENTIALS | ALWAYS_SHOW_UI | EXCLUDE_CERTIFICATES | DO_NOT_PERSIST
            )
            if status == _CANCELED:
                return
            if status:
                raise CredentialError("Could not open the Windows credential dialog.")
            self._store.save(proxy, BasicCredentials(username.value, password.value))
        finally:
            ct.memset(username, 0, ct.sizeof(username))
            ct.memset(password, 0, ct.sizeof(password))
        self._message(parent, "Proxy credentials saved.", _CAPTION, 0x40)

    def confirm_plaintext(
        self, parent: int | None, proxy: Endpoint, *, include_external_ip: bool = False
    ) -> AuthenticationPolicy | None:
        """Offer one operation-local exception with No as the default."""
        scope = (
            "the HTTPS and external IP checks"
            if include_external_ip
            else "the HTTPS check"
        )
        if (
            not proxy.tls_proxy
            and self._message(
                parent,
                f"Send saved Basic credentials to {proxy.proxy_url} for {scope} in this run?\n\n"
                "Anyone able to observe this unencrypted connection can read the username and password.",
                _CAPTION,
                0x124,
            )
            == 6
        ):
            return AuthenticationPolicy(
                plaintext_basic_opt_in=proxy, include_external_ip=include_external_ip
            )
        return None
