import io
import ssl
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import pytest

from proxy_toggle.core.proxy import ProxyManager, ProxyState
from proxy_toggle.diagnostics import probe as wire
from proxy_toggle.diagnostics.http_response import (
    InvalidResponse,
    read_response,
    read_small_body,
)
from proxy_toggle.diagnostics.probe import Endpoint, ProbeResult, ProxyReply
from proxy_toggle.ui.live_proxy import LiveProxyServices
from proxy_toggle.ui.verification import VerificationOperations

STATE = ProxyState(True, "proxy.example.invalid:8080", "", "", False, False)
REACHABLE = ProbeResult(proxy_reply=ProxyReply.REACHABLE, proxy_response_ms=233.1)
CHALLENGE = (
    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
    b'Proxy-Authenticate: Basic realm="fixture"\r\nContent-Length: 12\r\n\r\n'
)


@pytest.fixture
def gui():
    manager = Mock(spec=ProxyManager)
    manager.read_state.return_value = STATE
    transport = Mock(return_value=REACHABLE)
    live = LiveProxyServices(
        manager, VerificationOperations(manager, transport=transport)
    )
    try:
        assert live.refresh()
        assert finish(live).status == "Not checked"
        transport.assert_not_called()
        yield live, manager, transport
    finally:
        live.close()


def finish(live):
    live._job.result(timeout=5)
    assert live.finish()
    return live.connection()


@pytest.mark.parametrize("automatic", [False, True])
def test_reachability_uses_only_explicit_proxy_route(gui, automatic):
    live, _, transport = gui
    assert live.request_check(automatic=automatic)
    view = finish(live)
    assert (view.icon, view.status, view.response_time) == (
        "connected",
        "Reachable",
        "233 ms",
    )
    assert "Proxy enabled" in view.tooltip and "Response time: 233 ms" in view.tooltip
    assert view.last_check != "\u2014"
    transport.assert_called_once()
    target, proxy, _ = transport.call_args.args
    assert target.endpoint == Endpoint("example.com", 443)
    assert proxy == Endpoint("proxy.example.invalid", 8080)
    assert transport.call_args.kwargs == {"read_ip": False}


@pytest.mark.parametrize(
    "state", [replace(STATE, enabled=False), replace(STATE, server="")]
)
def test_off_and_invalid_configuration_never_call_transport(gui, state):
    live, manager, transport = gui
    manager.read_state.return_value = state
    assert live.refresh()
    finish(live)
    if state.enabled:
        assert live.request_check()
        view = finish(live)
        assert (view.icon, view.status) == ("warning", "Invalid proxy setup")
    else:
        assert not live.request_check() and not live.request_check(automatic=True)
        assert live.connection().icon == "off"
    transport.assert_not_called()


def test_check_queued_during_poll_does_not_use_stale_route(gui):
    live, manager, transport = gui
    entered, release = Event(), Event()

    def read():
        entered.set()
        assert release.wait(5)
        return replace(STATE, server="changed.invalid:8080")

    manager.read_state.side_effect = read
    assert live.refresh()
    try:
        assert entered.wait(5)
        assert not live.connection().busy
        assert live.request_check()
        assert not live.request_check(automatic=True)
        transport.assert_not_called()
    finally:
        release.set()
    view = finish(live)
    assert view.status == "Not checked" and view.revision > 1
    transport.assert_not_called()


@pytest.mark.parametrize(
    "when", ["during", "after", "cancel", "auto_off", "shutdown", "failure"]
)
def test_serialized_and_stale_checks(gui, when):
    live, manager, transport = gui
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        if when == "failure":
            raise RuntimeError("private fixture message")
        return REACHABLE

    transport.side_effect = delayed
    assert live.request_check(automatic=when == "auto_off")
    try:
        assert entered.wait(5)
        assert not live.request_check() and not live.request_check(automatic=True)
        assert not live.refresh()
        live.request_proxy_enabled(False, live.connection().revision)
        manager.set_enabled_if_current.assert_not_called()
        if when == "during":
            manager.read_state.return_value = replace(STATE, bypass="changed")
        elif when == "cancel":
            live.cancel_check()
        elif when in ("after", "auto_off"):
            live.cancel_automatic_check()
        elif when == "shutdown":
            live.cancel_check()
    finally:
        release.set()
    if when == "shutdown":
        live.close()
        assert not live.finish() and not live.request_check() and not live.refresh()
        return
    view = finish(live)
    if when == "after":
        assert view.status == "Reachable"
        manager.read_state.return_value = replace(STATE, server="other.invalid:8080")
        assert live.refresh()
        view = finish(live)
    if when == "failure":
        assert (view.icon, view.status) == ("error", "Check failed")
        assert "private" not in repr(view)
    else:
        assert view.status == "Not checked" and view.response_time == "\u2014"
    transport.assert_called_once()


@pytest.mark.parametrize(
    "reply, icon, status, has_time",
    [
        (CHALLENGE, "connected", "Reachable", True),
        (
            CHALLENGE.replace(
                b"Content-Length: 12", b"Transfer-Encoding: gzip, chunked"
            ),
            "connected",
            "Reachable",
            True,
        ),
        (
            CHALLENGE.replace(
                b"Content-Length: 12",
                b'Transfer-Encoding: custom; param="a,b"\r\nTransfer-Encoding: ChUnKeD',
            ),
            "connected",
            "Reachable",
            True,
        ),
        (
            CHALLENGE.replace(
                b"Content-Length: 12", b"Transfer-Encoding: gzip, deflate"
            ),
            "connected",
            "Reachable",
            True,
        ),
        (b"HTTP/1.1 200 OK\r\n\r\n", "connected", "Reachable", True),
        (b"HTTP/1.1 502 Gateway Error\r\n\r\n", "warning", "Unexpected response", True),
        (
            b"HTTP/1.1 407 Missing Challenge\r\n\r\n",
            "warning",
            "Unexpected response",
            True,
        ),
        (
            b"HTTP/1.1 407 Broken\r\nProxy-Authenticate: @!\r\n\r\n",
            "warning",
            "Unexpected response",
            True,
        ),
        (b"not HTTP\r\n", "warning", "Unexpected response", False),
        (b"", "error", "Unreachable", False),
        (TimeoutError(), "error", "Unreachable", False),
    ],
)
def test_wire_reply_and_response_time(monkeypatch, reply, icon, status, has_time):
    clock = 100.0

    def connect(*args):
        nonlocal clock
        clock += 0.900
        return connection, ("proxy fixture",)

    def read(buffer):
        nonlocal clock
        clock += 0.233
        if isinstance(reply, Exception):
            raise reply
        buffer[: len(reply)] = reply
        return len(reply)

    connection = Mock()
    connection.recv_into.side_effect = read
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    resolve = Mock(return_value=["proxy fixture"])
    forbidden_tls = Mock(side_effect=AssertionError("Never start origin TLS"))
    monkeypatch.setattr(wire, "monotonic", lambda: clock)
    monkeypatch.setattr(wire, "_resolve", resolve)
    monkeypatch.setattr(wire, "_connect", connect)
    monkeypatch.setattr(wire, "_make_tls_context", forbidden_tls)
    reader = Mock(read_state=Mock(return_value=STATE))
    result = VerificationOperations(reader).check(STATE, Event())
    assert (result.icon, result.status) == (icon, status)
    assert (result.response_time == "233 ms") is has_time
    if not has_time:
        assert result.response_time == "\u2014"
    connection.sendall.assert_called_once_with(
        b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"
    )
    connection.recv_into.assert_called_once()
    connection.__exit__.assert_called_once()
    assert resolve.call_args.args[0] == Endpoint("proxy.example.invalid", 8080)
    forbidden_tls.assert_not_called()


@pytest.mark.parametrize(
    "fields",
    [
        b"Transfer-Encoding: gzip, chunked\r\nContent-Length: 12",
        b"Transfer-Encoding: chunked, gzip",
        b"Transfer-Encoding: chunked, chunked",
        b"Transfer-Encoding: gzip,,chunked",
        b"Transfer-Encoding: gzip, ",
        b"Transfer-Encoding: chunked; invalid=1",
        b'Transfer-Encoding: custom; bad="unclosed, chunked',
        b"Transfer-Encoding: ",
    ],
)
def test_407_headers_only_rejects_malformed_framing(fields):
    headers = CHALLENGE.replace(b"Content-Length: 12", fields)
    with pytest.raises(InvalidResponse):
        read_response(io.BytesIO(headers), connect=True, headers_only=True)


def test_transfer_coding_lists_do_not_enable_body_decoding():
    headers = CHALLENGE.replace(
        b"Content-Length: 12", b"Transfer-Encoding: gzip, chunked"
    )
    with pytest.raises(InvalidResponse):
        read_response(io.BytesIO(headers), connect=True)
    with pytest.raises(InvalidResponse):
        read_response(
            io.BytesIO(headers.replace(b"HTTP/1.1", b"HTTP/1.0")),
            connect=True,
            headers_only=True,
        )
    stream = io.BytesIO(headers)
    response = read_response(stream, connect=True, headers_only=True)
    assert response.chunked and stream.tell() == len(headers)
    with pytest.raises(InvalidResponse, match="headers-only"):
        read_small_body(stream, response, 64)


@pytest.mark.parametrize("certificate_valid", [False, True])
def test_https_checks_only_verified_proxy_tls(monkeypatch, certificate_valid):
    state = replace(STATE, server="https://proxy.example.invalid:8443")
    peer = Mock()
    peer.__enter__ = Mock(return_value=peer)
    peer.__exit__ = Mock(return_value=False)
    tls = Mock()
    tls.__enter__ = Mock(return_value=tls)
    tls.__exit__ = Mock(return_value=False)

    def read(buffer):
        buffer[: len(CHALLENGE)] = CHALLENGE
        return len(CHALLENGE)

    tls.recv_into.side_effect = read
    context = Mock()
    context.wrap_socket.return_value = tls
    if not certificate_valid:
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError()
    monkeypatch.setattr(wire, "_make_tls_context", lambda: context)
    monkeypatch.setattr(wire, "_resolve", lambda *args: [("fixture",)])
    monkeypatch.setattr(wire, "_connect", lambda *args: (peer, ("fixture",)))
    reader = Mock(read_state=Mock(return_value=state))
    result = VerificationOperations(reader).check(state, Event())
    context.wrap_socket.assert_called_once_with(
        peer, server_hostname="proxy.example.invalid", suppress_ragged_eofs=False
    )
    peer.sendall.assert_not_called()
    if certificate_valid:
        assert result.status == "Reachable"
        tls.sendall.assert_called_once_with(
            b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"
        )
    else:
        assert (result.icon, result.status) == ("warning", "Certificate unverified")
        tls.sendall.assert_not_called()


def test_reachability_transport_rejects_direct_ip_and_authentication():
    target = wire.Target(Endpoint("example.com", 443), "/")
    proxy = Endpoint("proxy.example.invalid", 8080)
    cases = [
        (None, {"read_ip": False}),
        (proxy, {"read_ip": True}),
        (proxy, {"read_ip": False, "authentication": Mock()}),
        (proxy, {"read_ip": False, "authenticator": Mock()}),
    ]
    for endpoint, options in cases:
        with pytest.raises(ValueError, match="unauthenticated proxy route"):
            wire.probe(target, endpoint, 5, proxy_response_only=True, **options)
