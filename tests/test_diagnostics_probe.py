import socket
import ssl
from collections import deque
from threading import BoundedSemaphore, Event
from unittest.mock import Mock

import pytest

from proxy_toggle.diagnostics import probe as network
from proxy_toggle.diagnostics.probe import Authentication, Endpoint, Outcome, Target

TARGET = Target(Endpoint("target.example", 443), "/probe")
PROXY = Endpoint("proxy.example", 8080)
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"


class Wire:
    def __init__(self, *replies: bytes) -> None:
        self.replies = deque(replies)
        self.sent = []
        self.timeout = None
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        self.closed = True

    def settimeout(self, timeout):
        assert timeout > 0
        self.timeout = timeout

    def sendall(self, data):
        self.sent.append(data)

    def recv_into(self, buffer):
        if not self.replies:
            return 0
        next_bytes = self.replies.popleft()
        count = min(len(buffer), len(next_bytes))
        buffer[:count] = next_bytes[:count]
        if count < len(next_bytes):
            self.replies.appendleft(next_bytes[count:])
        return count


@pytest.fixture
def transport(monkeypatch):
    raw, tls = Wire(OK), Wire(OK)
    resolve = Mock(return_value=["resolved"])
    connect = Mock(return_value=raw)
    context = Mock()
    context.wrap_socket.return_value = tls
    monkeypatch.setattr(network, "_resolve", resolve)
    monkeypatch.setattr(network, "_connect", connect)
    monkeypatch.setattr(network, "_make_tls_context", Mock(return_value=context))
    return raw, tls, resolve, connect, context


@pytest.mark.parametrize("proxy", [None, PROXY])
def test_https_uses_explicit_first_hop_and_verifies_origin_tls(
    transport, monkeypatch, proxy
):
    raw, tls, resolve, connect, context = transport
    monkeypatch.setenv("HTTPS_PROXY", "http://ignored.example:80")
    result = network.probe(TARGET, proxy, 2, read_ip=False)
    assert resolve.call_count == connect.call_count == 1
    assert resolve.call_args.args[0] == (proxy or TARGET.endpoint)
    assert (
        result.dns.outcome is result.tcp.outcome is result.https.outcome is Outcome.PASS
    )
    assert all(
        check.elapsed_ms >= 0 for check in (result.dns, result.tcp, result.https)
    )
    assert result.http_status == 200 and result.ip_check.outcome is Outcome.SKIPPED
    assert result.authentication is (
        Authentication.NOT_REQUIRED if proxy else Authentication.NOT_APPLICABLE
    )
    assert result.connect_status == (200 if proxy else None)
    assert raw.sent == (
        [b"CONNECT target.example:443 HTTP/1.1\r\nHost: target.example:443\r\n\r\n"]
        if proxy
        else []
    )
    context.wrap_socket.assert_called_once_with(
        raw, server_hostname="target.example", suppress_ragged_eofs=False
    )
    assert tls.sent[0].startswith(b"GET /probe HTTP/1.1\r\n")
    assert raw.closed and tls.closed


def test_proxy_407_reports_schemes_without_credentials_or_retry(transport):
    raw, _, resolve, connect, context = transport
    raw.replies = deque(
        [
            b"HTTP/1.1 407 Proxy Authentication Required\r\n"
            b'Proxy-Authenticate: Digest realm="private, Basic injected", Basic realm="private"\r\n'
            b"Proxy-Authenticate: Negotiate confidential-token\r\nContent-Length: 0\r\n\r\n"
        ]
    )
    result = network.probe(TARGET, PROXY, 2, read_ip=False)
    assert result.authentication is Authentication.REQUIRED
    assert result.authentication_schemes == ("basic", "digest", "negotiate")
    assert result.unsupported_authentication_schemes == ("digest", "negotiate")
    assert result.connect_status == 407
    assert result.https.outcome is Outcome.FAIL
    assert result.https.elapsed_ms is not None
    assert "private" not in repr(result) and "token" not in repr(result)
    assert len(raw.sent) == resolve.call_count == connect.call_count == 1
    assert b"Proxy-Authorization" not in raw.sent[0]
    context.wrap_socket.assert_not_called()


def test_tls_failure_does_not_retry_with_a_different_route(transport):
    raw, _, resolve, connect, context = transport
    context.wrap_socket.side_effect = ssl.SSLCertVerificationError("private")
    result = network.probe(TARGET, PROXY, 2, read_ip=False)
    assert result.https.outcome is Outcome.FAIL and result.http_status is None
    assert result.authentication is Authentication.NOT_REQUIRED
    assert resolve.call_count == connect.call_count == 1
    assert raw.closed and "private" not in repr(result)


@pytest.mark.parametrize("step", ["dns", "tcp"])
def test_timeout_marks_only_attempted_steps(transport, step):
    _, _, resolve, connect, context = transport
    (resolve if step == "dns" else connect).side_effect = TimeoutError
    result = network.probe(TARGET, PROXY, 2, read_ip=False)
    assert getattr(result, step).outcome is Outcome.TIMEOUT
    assert result.https.outcome is Outcome.SKIPPED
    assert result.authentication is Authentication.NOT_CHECKED
    if step == "dns":
        connect.assert_not_called()
    context.wrap_socket.assert_not_called()


def test_slow_response_cannot_reset_deadline(transport, monkeypatch):
    _, tls, _, _, _ = transport
    seconds = 0.0
    read = tls.recv_into
    tls.replies = deque([b"HTTP/", b"1.1 "])

    def slow(buffer):
        nonlocal seconds
        seconds += 0.6
        return read(buffer)

    tls.recv_into = slow
    monkeypatch.setattr(network, "monotonic", lambda: seconds)
    result = network.probe(TARGET, None, 1, read_ip=False)
    assert result.https.outcome is Outcome.TIMEOUT
    assert result.http_status is None and tls.closed


@pytest.mark.parametrize(
    ("status", "body", "address"),
    [
        (200, b"203.0.113.4\n", "203.0.113.4"),
        (200, b"2001:db8::42", "2001:db8::42"),
        (200, b" " * 65, None),
        (200, b"2001:db8::42%private", None),
        (200, b'{"ip":"203.0.113.4"}', None),
        (302, b"203.0.113.4", None),
        (401, b"203.0.113.4", None),
    ],
)
def test_external_ip_requires_small_plain_response_and_does_not_follow_redirects(
    transport, status, body, address
):
    _, tls, resolve, _, _ = transport
    tls.replies = deque(
        [
            f"HTTP/1.1 {status} Test\r\nContent-Length: {len(body)}\r\n"
            "Location: https://other.example/\r\n\r\n".encode("ascii")
            + body
        ]
    )
    result = network.probe(TARGET, None, 2, read_ip=True)
    assert result.https.outcome is Outcome.PASS and result.http_status == status
    assert result.authentication is Authentication.NOT_APPLICABLE
    assert result.external_ip == address
    assert result.ip_check.outcome is (Outcome.PASS if address else Outcome.FAIL)
    assert len(tls.sent) == resolve.call_count == 1
    if address:
        assert address not in repr(result)


def test_os_dns_workers_are_bounded_after_timeout(monkeypatch):
    running, release, finished = Event(), Event(), Event()

    def blocked_lookup(*args, **kwargs):
        running.set()
        try:
            assert release.wait(5)
            return []
        finally:
            finished.set()

    lookup = Mock(side_effect=blocked_lookup)
    monkeypatch.setattr(network, "_resolver_slot", BoundedSemaphore(1))
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    try:
        with pytest.raises(TimeoutError):
            network._resolve(TARGET.endpoint, network._Deadline(0.05))
        assert running.wait(5)
        with pytest.raises(TimeoutError):
            network._resolve(TARGET.endpoint, network._Deadline(0.05))
        lookup.assert_called_once_with("target.example", 443, type=socket.SOCK_STREAM)
    finally:
        release.set()
        assert finished.wait(5)


def test_incomplete_external_ip_response_is_rejected(transport):
    _, tls, _, _, _ = transport
    tls.replies = deque([b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n203.0.113.4"])
    result = network.probe(TARGET, None, 2, read_ip=True)
    assert result.http_status == 200
    assert result.ip_check.outcome is Outcome.FAIL
    assert result.external_ip is None


@pytest.mark.parametrize("proxy", [None, PROXY])
def test_eof_cannot_terminate_headers(transport, proxy):
    raw, tls, _, _, context = transport
    if proxy:
        raw.replies = deque(
            [b'HTTP/1.1 407 Denied\r\nProxy-Authenticate: Basic realm="test"\r\n']
        )
    else:
        tls.replies = deque([b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n"])
    result = network.probe(TARGET, proxy, 2, read_ip=False)
    assert result.https.outcome is Outcome.FAIL
    assert result.http_status is None and result.connect_status is None
    assert result.authentication is not Authentication.REQUIRED
    if proxy:
        context.wrap_socket.assert_not_called()


@pytest.mark.parametrize("proxy", [None, PROXY])
def test_complete_final_response_after_interim_headers(transport, proxy):
    raw, tls, _, _, _ = transport
    wire = raw if proxy else tls
    wire.replies = deque([b"HTTP/1.1 103 Early Hints\r\nLink: </test>\r\n\r\n" + OK])
    result = network.probe(TARGET, proxy, 2, read_ip=False)
    assert result.https.outcome is Outcome.PASS and result.http_status == 200
    assert result.connect_status == (200 if proxy else None)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"B\r\n203.0.113.4\r\n0\r\n", Outcome.FAIL),
        (b"B\r\n203.0.113.4\r\n0\r\nX-Test: value\r\n", Outcome.FAIL),
        (b"B\r\n203.0.113.4XX0\r\n\r\n", Outcome.FAIL),
        (b'B;note="a;b"\r\n203.0.113.4\r\n0\r\nX-Test: value\r\n\r\n', Outcome.PASS),
    ],
)
def test_ip_chunked_framing_requires_delimiters_and_complete_trailers(
    transport, body, expected
):
    _, tls, _, _, _ = transport
    tls.replies = deque(
        [b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + body]
    )
    result = network.probe(TARGET, None, 2, read_ip=True)
    assert result.ip_check.outcome is expected
    assert result.external_ip == ("203.0.113.4" if expected is Outcome.PASS else None)


def test_successful_last_read_after_deadline_is_a_timeout(transport, monkeypatch):
    _, tls, _, _, _ = transport
    seconds = 0.0
    read = tls.recv_into

    def read_late(buffer):
        nonlocal seconds
        count = read(buffer)
        seconds = 1.1
        return count

    tls.recv_into = read_late
    monkeypatch.setattr(network, "monotonic", lambda: seconds)
    result = network.probe(TARGET, None, 1, read_ip=False)
    assert result.https.outcome is Outcome.TIMEOUT
    assert result.http_status is None


def test_sslkeylogfile_is_not_used_and_verification_stays_enabled(monkeypatch):
    raw, tls = Wire(), Wire(OK)
    monkeypatch.setattr(network, "_resolve", Mock(return_value=["resolved"]))
    monkeypatch.setattr(network, "_connect", Mock(return_value=raw))
    keylog_setter = Mock()
    verify = Mock(return_value=tls)
    monkeypatch.setenv("SSLKEYLOGFILE", "must-not-be-created.log")
    monkeypatch.setattr(
        ssl.SSLContext, "keylog_filename", property(lambda _: None, keylog_setter)
    )
    monkeypatch.setattr(
        ssl.SSLContext, "wrap_socket", lambda context, *args, **kwargs: verify(context)
    )
    result = network.probe(TARGET, None, 2, read_ip=False)
    assert result.https.outcome is Outcome.PASS
    keylog_setter.assert_not_called()
    context = verify.call_args.args[0]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


def test_malformed_basic_is_not_advertised(transport):
    raw, _, _, _, _ = transport
    raw.replies = deque([b"HTTP/1.1 407 Denied\r\nProxy-Authenticate: Basic @\r\n\r\n"])
    result = network.probe(TARGET, PROXY, 2, read_ip=False)
    assert result.authentication is Authentication.REQUIRED
    assert result.authentication_schemes == ()


def test_rejected_connect_records_elapsed_time(transport):
    raw, _, _, _, context = transport
    raw.replies = deque([b"HTTP/1.1 403 Denied\r\nContent-Length: 0\r\n\r\n"])
    result = network.probe(TARGET, PROXY, 2, read_ip=False)
    assert result.connect_status == 403
    assert result.https.outcome is Outcome.FAIL and result.https.elapsed_ms is not None
    context.wrap_socket.assert_not_called()


@pytest.mark.parametrize("step", ["dns", "tcp"])
def test_late_success_from_dns_or_tcp_is_rejected(transport, monkeypatch, step):
    raw, _, resolve, connect, _ = transport
    seconds = 0.0

    def complete_late(*_):
        nonlocal seconds
        seconds = 1.1
        return ["resolved"] if step == "dns" else raw

    (resolve if step == "dns" else connect).side_effect = complete_late
    monkeypatch.setattr(network, "monotonic", lambda: seconds)
    result = network.probe(TARGET, None, 1, read_ip=False)
    assert getattr(result, step).outcome is Outcome.TIMEOUT
    assert result.https.outcome is Outcome.SKIPPED
    if step == "tcp":
        assert raw.closed
    else:
        connect.assert_not_called()


def test_tls_context_setup_cannot_hold_the_caller_past_the_deadline(
    transport, monkeypatch
):
    raw, _, _, _, context = transport
    entered, release, finished = Event(), Event(), Event()

    def slow_context():
        entered.set()
        try:
            assert release.wait(5)
            return context
        finally:
            finished.set()

    monkeypatch.setattr(network, "_tls_context_slot", BoundedSemaphore(1))
    monkeypatch.setattr(network, "_make_tls_context", slow_context)
    try:
        result = network.probe(TARGET, None, 0.05, read_ip=False)
        assert entered.wait(5) and not finished.is_set()
        assert result.https.outcome is Outcome.TIMEOUT and raw.closed
        context.wrap_socket.assert_not_called()
    finally:
        release.set()
        assert finished.wait(5)


def test_late_ip_body_cannot_pass_with_buffered_origin_headers(transport, monkeypatch):
    _, tls, _, _, _ = transport
    tls.replies = deque(
        [b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n", b"203.0.113.4"]
    )
    seconds, reads = 0.0, 0
    read = tls.recv_into

    def slow_body(buffer):
        nonlocal seconds, reads
        reads += 1
        if reads == 2:
            seconds = 1.1
        return read(buffer)

    tls.recv_into = slow_body
    monkeypatch.setattr(network, "monotonic", lambda: seconds)
    result = network.probe(TARGET, None, 1, read_ip=True)
    assert result.https.outcome is Outcome.PASS
    assert result.ip_check.outcome is Outcome.TIMEOUT and result.external_ip is None


def test_late_connect_challenge_is_not_accepted(transport, monkeypatch):
    raw, _, _, _, context = transport
    raw.replies = deque(
        [b'HTTP/1.1 407 Denied\r\nProxy-Authenticate: Basic realm="test"\r\n\r\n']
    )
    seconds = 0.0
    read = raw.recv_into

    def late(buffer):
        nonlocal seconds
        count = read(buffer)
        seconds = 1.0
        return count

    raw.recv_into = late
    monkeypatch.setattr(network, "monotonic", lambda: seconds)
    result = network.probe(TARGET, PROXY, 1, read_ip=False)
    assert result.https.outcome is Outcome.TIMEOUT
    assert (
        result.authentication is Authentication.NOT_CHECKED
        and result.connect_status is None
    )
    context.wrap_socket.assert_not_called()


def test_conflicting_framing_on_a_407_does_not_expose_a_challenge(transport):
    raw, _, _, _, context = transport
    raw.replies = deque(
        [
            b'HTTP/1.1 407 Denied\r\nProxy-Authenticate: Basic realm="test"\r\n'
            b"Content-Length: 0\r\nTransfer-Encoding: chunked\r\n\r\n"
        ]
    )
    result = network.probe(TARGET, PROXY, 1, read_ip=False)
    assert result.https.outcome is Outcome.FAIL
    assert result.authentication is Authentication.NOT_CHECKED
    assert result.authentication_schemes == ()
    context.wrap_socket.assert_not_called()


@pytest.mark.parametrize(
    "prefix",
    [
        b"HTTP/1.1 101 Switching Protocols\r\n\r\n",
        b"HTTP/1.1 103 Early Hints\r\n\r\n" * 9,
    ],
)
def test_protocol_switch_and_excess_interims_do_not_appear_as_success(
    transport, prefix
):
    _, tls, _, _, _ = transport
    tls.replies = deque([prefix + OK])
    result = network.probe(TARGET, None, 2, read_ip=False)
    assert result.https.outcome is Outcome.FAIL
    assert result.http_status is None
