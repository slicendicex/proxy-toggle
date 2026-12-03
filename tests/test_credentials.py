import ctypes as ct
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from proxy_toggle.diagnostics.auth import (
    BasicCredentials,
    CredentialError,
    HopProtection,
    StoredBasicAuthenticator,
    parse_challenges,
)
from proxy_toggle.diagnostics.probe import Endpoint
from proxy_toggle.windows import credentials as native

PROXY = Endpoint("proxy.example", 8080)
SUBSTITUTE = Endpoint("proxy.example", 8080, tls_proxy=True)
FIXTURE = BasicCredentials("fixture-user", "fixture-password")


def test_basic_authorization_is_exact_lookup_and_redacted():
    store = Mock()
    store.read.return_value = BasicCredentials("test", "fixture")
    authenticator = StoredBasicAuthenticator(store)
    challenge = parse_challenges(['Basic realm="fixture"'])[0]
    assert authenticator.authorization(
        PROXY, challenge, protection=HopProtection.VERIFIED_TLS
    ) == ("Basic dGVzdDpmaXh0dXJl")
    store.read.assert_called_once_with(PROXY)
    assert "fixture" not in repr(FIXTURE)
    with pytest.raises(CredentialError):
        BasicCredentials("invalid:user", "fixture")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native structures")
def test_generic_credentials_save_replace_read_and_delete_exact_target(monkeypatch):
    records = {}
    allocations = []

    def save(pointer, flags):
        item = ct.cast(pointer, ct.POINTER(native._Credential)).contents
        assert (flags, item.type, item.persist) == (0, 1, 2)
        blob = ct.string_at(item.blob, item.blob_size)
        records[item.target] = (item.username, blob)
        return True

    def read(target, kind, flags, output):
        assert (kind, flags) == (1, 0)
        entry = records.get(target)
        if entry is None:
            return False
        username, blob = entry
        buffer = ct.create_string_buffer(blob)
        item = native._Credential(
            target=target,
            type=1,
            username=username,
            blob_size=len(blob),
            blob=ct.addressof(buffer),
        )
        allocations.append((item, buffer))
        ct.cast(output, ct.POINTER(ct.POINTER(native._Credential)))[0] = ct.pointer(
            item
        )
        return True

    def free(pointer):
        _, secret = allocations.pop()
        assert pointer.contents.blob == ct.addressof(secret)
        assert not any(secret.raw)

    def delete(target, kind, flags):
        assert (kind, flags) == (1, 0)
        return records.pop(target, None) is not None

    bindings = SimpleNamespace(
        CredWriteW=Mock(side_effect=save),
        CredReadW=Mock(side_effect=read),
        CredFree=Mock(side_effect=free),
        CredDeleteW=Mock(side_effect=delete),
    )
    monkeypatch.setattr(native, "_load", lambda _: bindings)
    monkeypatch.setattr(ct, "get_last_error", lambda: 1168)
    store = native.WindowsCredentialStore()
    assert store.read(PROXY) is None
    store.save(PROXY, FIXTURE)
    store.save(SUBSTITUTE, BasicCredentials("fixture", ""))
    replacement = BasicCredentials("replacement", "synthetic-😀")
    store.save(PROXY, replacement)
    with monkeypatch.context() as patch:
        patch.setattr(
            ct, "wstring_at", Mock(side_effect=AssertionError("Decoded secret"))
        )
        assert store.version(PROXY) is not None
    assert bindings.CredFree.call_count == 1
    assert store.read(PROXY) == replacement
    assert store.read(SUBSTITUTE) == BasicCredentials("fixture", "")
    assert len(records) == 2 and bindings.CredFree.call_count == 3
    store.delete(PROXY)
    store.delete(PROXY)
    assert store.read(PROXY) is None and store.read(SUBSTITUTE) is not None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native structures")
@pytest.mark.parametrize("status", [0, 1223])
def test_native_dialog_writes_only_after_accepting_and_clears_buffers(
    monkeypatch, status
):
    retained = []

    def prompt(
        info,
        target,
        reserved,
        error,
        user,
        user_size,
        password,
        password_size,
        save,
        flags,
    ):
        retained.extend((user, password))
        assert flags & 2  # CredUI itself never saves.
        assert (
            PROXY.proxy_url
            in ct.cast(info, ct.POINTER(native._PromptInfo)).contents.message
        )
        if status == 0:
            user.value, password.value = FIXTURE.username, FIXTURE.password
        return status

    api = SimpleNamespace(
        MessageBoxW=Mock(return_value=6),
        CredUIPromptForCredentialsW=Mock(side_effect=prompt),
    )
    monkeypatch.setattr(native, "_load", lambda _: api)
    store = Mock()
    endpoint = Mock(return_value=PROXY)
    dialog = native.CredentialDialog(endpoint, store)
    dialog.manage(None, delete=False)
    endpoint.assert_called_once()
    assert all(not buffer.value for buffer in retained)
    if status == 0:
        store.save.assert_called_once_with(PROXY, FIXTURE)
    else:
        store.save.assert_not_called()
    api.MessageBoxW.return_value = 7
    dialog.manage(None, delete=True)
    store.delete.assert_not_called()
    assert dialog.confirm_plaintext(None, PROXY) is None
    api.MessageBoxW.return_value = 6
    dialog.manage(None, delete=True)
    store.delete.assert_called_once_with(PROXY)
    policy = dialog.confirm_plaintext(None, PROXY)
    assert policy.plaintext_basic_opt_in == PROXY
    assert "Anyone able to observe" in api.MessageBoxW.call_args.args[1]
    assert api.MessageBoxW.call_args.args[3] & 0x100  # Default No.
    assert not policy.include_external_ip
    scoped = dialog.confirm_plaintext(None, PROXY, include_external_ip=True)
    assert scoped.plaintext_basic_opt_in == PROXY and scoped.include_external_ip
    assert "HTTPS and external IP checks" in api.MessageBoxW.call_args.args[1]
    assert dialog.confirm_plaintext(None, SUBSTITUTE) is None
