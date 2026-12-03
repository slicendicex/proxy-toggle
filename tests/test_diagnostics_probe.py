import socket
import ssl
from collections import deque
from threading import BoundedSemaphore, Event
from unittest.mock import Mock

import pytest

from proxy_toggle.diagnostics import probe as network
from proxy_toggle.diagnostics.auth import (
    AuthenticationPolicy,
    AuthenticationRequest,
    HopProtection,
)
from proxy_toggle.diagnostics.probe import Authentication, Endpoint, Outcome, Target

TARGET = Target(Endpoint("target.example", 443), "/probe")
PROXY = Endpoint("proxy.example", 8080)
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
BASIC_407 = (
    b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="test"\r\n'
    b"Content-Length: 100\r\n\r\n"
)
TEST_AUTHORIZATION = "Basic dGVzdDpmaXh0dXJl"
ADDRESS = (
    socket.AF_INET,
    socket.SOCK_STREAM,
    socket.IPPROTO_TCP,
    "",
    ("192.0.2.1", 8080),
)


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


def test_plaintext_consent_retries_on_a_fresh_socket_and_only_in_connect(transport):
    first, origin, resolve, connect, _ = transport
    first.replies = deque([BASIC_407])
    retry = Wire(OK)

    def reconnect(*args):
        if connect.call_count == 1:
            return first, ADDRESS
        assert first.closed
        return retry, ADDRESS

    connect.side_effect = reconnect
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
        authenticator=provider,
    )
    assert result.authentication is Authentication.SUCCEEDED
    assert result.https.outcome is Outcome.PASS
    assert connect.call_args_list[0] == connect.call_args_list[1]
    resolve.assert_called_once()
    assert b"Proxy-Authorization:" not in first.sent[0]
    assert (
        b"Proxy-Authorization: " + TEST_AUTHORIZATION.encode() + b"\r\n"
        in retry.sent[0]
    )
    assert b"Proxy-Authorization:" not in origin.sent[0]
    assert first.closed and retry.closed
    args, kwargs = provider.authorization.call_args
    assert args[0] == PROXY and args[1].scheme == "basic"
    assert kwargs == {"protection": HopProtection.PLAINTEXT_HTTP}
    assert TEST_AUTHORIZATION not in repr(result)


@pytest.mark.parametrize(
    "request_auth,response",
    [
        (None, BASIC_407),
        (AuthenticationRequest(PROXY), BASIC_407),
        (
            AuthenticationRequest(
                PROXY, AuthenticationPolicy(Endpoint(PROXY.host, 80))
            ),
            BASIC_407,
        ),
        (
            AuthenticationRequest(
                Endpoint(PROXY.host, 80), AuthenticationPolicy(PROXY)
            ),
            BASIC_407,
        ),
        (
            AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
            BASIC_407.replace(b'Basic realm="test"', b"Negotiate opaque"),
        ),
    ],
)
def test_plain_proxy_never_looks_up_credentials_without_a_matching_consent_and_challenge(
    transport, request_auth, response
):
    first, _, resolve, connect, _ = transport
    first.replies = deque([response])
    provider = Mock()
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=request_auth,
        authenticator=provider,
    )
    assert result.authentication is Authentication.REQUIRED
    assert len(first.sent) == connect.call_count == resolve.call_count == 1
    provider.authorization.assert_not_called()


def test_plaintext_consent_is_consumed_even_when_first_probe_has_no_challenge(
    transport,
):
    first, _, _, connect, _ = transport
    subsequent = Wire(BASIC_407)
    connect.side_effect = [(first, ADDRESS), (subsequent, ADDRESS)]
    provider = Mock()
    policy = AuthenticationPolicy(PROXY)
    for expected in (Authentication.NOT_REQUIRED, Authentication.REQUIRED):
        result = network.probe(
            TARGET,
            PROXY,
            2,
            read_ip=False,
            authentication=AuthenticationRequest(PROXY, policy),
            authenticator=provider,
        )
        assert result.authentication is expected
    provider.authorization.assert_not_called()
    assert connect.call_count == 2


@pytest.mark.parametrize("tls_failure", [None, "first", "retry"])
def test_https_proxy_verifies_both_hops_before_sending_credentials(
    transport, monkeypatch, tls_failure
):
    first, origin, resolve, connect, context = transport
    proxy = Endpoint(PROXY.host, PROXY.port, tls_proxy=True)
    first_tls, retry_tcp, retry_tls = Wire(BASIC_407), Wire(), Wire(OK)
    origin_tunnel = Mock(return_value=origin)
    monkeypatch.setattr(network, "_TunnelTLS", origin_tunnel)
    connect.side_effect = [(first, ADDRESS), (retry_tcp, ADDRESS)]
    failure = ssl.SSLCertVerificationError("synthetic sensitive information")
    context.wrap_socket.side_effect = [
        failure if tls_failure == "first" else first_tls,
        failure if tls_failure == "retry" else retry_tls,
    ]
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    result = network.probe(
        TARGET,
        proxy,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(proxy),
        authenticator=provider,
    )
    assert resolve.call_args.args[0] == proxy
    assert all(
        call.kwargs["server_hostname"] == proxy.host
        for call in context.wrap_socket.call_args_list
    )
    assert not first.sent and not retry_tcp.sent
    if tls_failure:
        assert result.https.outcome is Outcome.FAIL
        assert connect.call_count == (1 if tls_failure == "first" else 2)
        provider.authorization.assert_not_called()
        origin_tunnel.assert_not_called()
        assert not retry_tls.sent
    else:
        assert result.authentication is Authentication.SUCCEEDED
        assert result.https.outcome is Outcome.PASS
        assert first_tls.closed and retry_tls.closed
        assert (
            provider.authorization.call_args.kwargs["protection"]
            is HopProtection.VERIFIED_TLS
        )
        assert origin_tunnel.call_args.args[:3] == (
            retry_tls,
            context,
            TARGET.endpoint.host,
        )
        assert b"Proxy-Authorization:" not in first_tls.sent[0] + origin.sent[0]
        assert TEST_AUTHORIZATION.encode() in retry_tls.sent[0]


@pytest.mark.parametrize(
    "authorization", [TEST_AUTHORIZATION, "Basic dGVzdA==\r\nX-Test: value", None]
)
def test_basic_retry_stops_after_rejection_or_unusable_authorization(
    transport, authorization
):
    first, _, _, connect, _ = transport
    first.replies = deque([BASIC_407])
    retry = Wire(BASIC_407)
    connect.side_effect = [(first, ADDRESS), (retry, ADDRESS)]
    provider = Mock()
    provider.authorization.return_value = authorization
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
        authenticator=provider,
    )
    provider.authorization.assert_called_once()
    assert connect.call_count == 2
    if authorization == TEST_AUTHORIZATION:
        assert result.authentication is Authentication.REJECTED and len(retry.sent) == 1
    else:
        assert result.authentication is Authentication.UNAVAILABLE and not retry.sent
    assert result.https.outcome is Outcome.FAIL and retry.closed


def test_layer04_review_retry_cannot_switch_dns_addresses(monkeypatch):
    first_address = ("192.0.2.10", 8080)
    second_address = ("192.0.2.11", 8080)
    addresses = [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)
        for address in (first_address, second_address)
    ]
    attempted = []
    alternates = []

    class Socket(Wire):
        def connect(self, address):
            attempted.append(address)
            if len(attempted) > 1 and address == first_address:
                raise OSError("challenging proxy IP is unavailable")
            if address == second_address:
                alternates.append(self)
                self.replies.append(OK)
            else:
                self.replies.append(BASIC_407)

    monkeypatch.setattr(network, "_resolve", Mock(return_value=addresses))
    monkeypatch.setattr(network.socket, "socket", lambda *args: Socket())
    context = Mock()
    context.wrap_socket.return_value = Wire(OK)
    monkeypatch.setattr(network, "_make_tls_context", Mock(return_value=context))
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
        authenticator=provider,
    )
    assert attempted == [first_address, first_address]
    assert not alternates
    assert result.https.outcome is Outcome.FAIL
    provider.authorization.assert_not_called()


def test_layer04_review_write_failure_traceback_has_no_basic_value(
    transport, monkeypatch
):
    first, _, _, connect, _ = transport
    first.replies = deque([BASIC_407])
    retry = Wire()
    retry.sendall = Mock(side_effect=OSError("synthetic write failure"))
    connect.side_effect = [(first, ADDRESS), (retry, ADDRESS)]
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    captured = []
    failure = network._failure

    def inspect_failure(start, error):
        traceback = error.__traceback__
        while traceback is not None:
            frame = traceback.tb_frame
            if frame.f_globals.get("__name__") == network.__name__:
                captured.append(
                    (
                        frame.f_code.co_name,
                        any(
                            TEST_AUTHORIZATION in value
                            if isinstance(value, str)
                            else isinstance(value, bytes)
                            and TEST_AUTHORIZATION.encode() in value
                            for value in frame.f_locals.values()
                        ),
                    )
                )
            traceback = traceback.tb_next
        return failure(start, error)

    monkeypatch.setattr(network, "_failure", inspect_failure)
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
        authenticator=provider,
    )
    assert result.https.outcome is Outcome.FAIL
    retry.sendall.assert_called_once()
    assert captured and not any(leaked for _, leaked in captured), captured


def test_authenticated_ssl_write_propagates_interrupt_without_retaining_request(
    transport, monkeypatch
):
    first, _, _, connect, context = transport
    proxy = Endpoint(PROXY.host, PROXY.port, tls_proxy=True)
    interrupt = KeyboardInterrupt()
    wrote_header = Event()

    class InterruptedTLS(Wire):
        _sslobj = object()
        sendall = ssl.SSLSocket.sendall

        def _checkClosed(self):
            assert not self.closed

        def send(self, data):
            if TEST_AUTHORIZATION.encode() in bytes(data):
                wrote_header.set()
            try:
                raise OSError("synthetic SSL interruption context")
            except OSError:
                raise interrupt

    first_tls, retry_tcp, retry_tls = Wire(BASIC_407), Wire(), InterruptedTLS()
    connect.side_effect = [(first, ADDRESS), (retry_tcp, ADDRESS)]
    context.wrap_socket.side_effect = [first_tls, retry_tls]
    origin = Mock()
    monkeypatch.setattr(network, "_TunnelTLS", origin)
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION

    with pytest.raises(KeyboardInterrupt) as caught:
        network.probe(
            TARGET,
            proxy,
            2,
            read_ip=False,
            authentication=AuthenticationRequest(proxy),
            authenticator=provider,
        )

    assert caught.value is interrupt and wrote_header.is_set()
    assert first.closed and first_tls.closed and retry_tcp.closed and retry_tls.closed
    assert connect.call_count == 2
    origin.assert_not_called()
    secret_frames = []
    error = caught.value
    while error is not None:
        trace = error.__traceback__
        while trace is not None:
            frame = trace.tb_frame
            if (
                frame.f_code.co_name
                != "test_authenticated_ssl_write_propagates_interrupt_without_retaining_request"
            ):
                for value in frame.f_locals.values():
                    if (
                        isinstance(value, bytes)
                        and TEST_AUTHORIZATION.encode() in value
                        or isinstance(value, str)
                        and TEST_AUTHORIZATION in value
                    ):
                        secret_frames.append(frame.f_code.co_name)
            trace = trace.tb_next
        error = error.__context__
    assert not secret_frames, secret_frames
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_layer04_review_tls_authentication_request_is_single_use(
    transport, monkeypatch
):
    _, _, _, connect, context = transport
    proxy = Endpoint(PROXY.host, PROXY.port, tls_proxy=True)
    request = AuthenticationRequest(proxy)
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    connect.side_effect = [(Wire(), ADDRESS) for _ in range(4)]
    context.wrap_socket.side_effect = [
        Wire(BASIC_407),
        Wire(OK),
        Wire(BASIC_407),
        Wire(OK),
    ]
    monkeypatch.setattr(network, "_TunnelTLS", lambda *args: Wire(OK))
    first = network.probe(
        TARGET, proxy, 2, read_ip=False, authentication=request, authenticator=provider
    )
    other = Target(Endpoint("other.example", 443), "/")
    second = network.probe(
        other, proxy, 2, read_ip=False, authentication=request, authenticator=provider
    )
    assert first.authentication is Authentication.SUCCEEDED
    assert second.authentication is Authentication.REQUIRED
    provider.authorization.assert_called_once()
    assert connect.call_count == 3


def test_layer04_review_authenticated_403_reports_rejected(transport):
    first, _, _, connect, _ = transport
    first.replies = deque([BASIC_407])
    retry = Wire(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
    connect.side_effect = [(first, ADDRESS), (retry, ADDRESS)]
    provider = Mock()
    provider.authorization.return_value = TEST_AUTHORIZATION
    result = network.probe(
        TARGET,
        PROXY,
        2,
        read_ip=False,
        authentication=AuthenticationRequest(PROXY, AuthenticationPolicy(PROXY)),
        authenticator=provider,
    )
    assert result.connect_status == 403
    assert result.https.outcome is Outcome.FAIL
    assert result.authentication is Authentication.REJECTED
    assert len(retry.sent) == 1


@pytest.mark.parametrize("separate_basic_challenge", [False, True])
def test_external_ip_authenticates_only_after_its_own_basic_challenge(
    transport, separate_basic_challenge
):
    from proxy_toggle.diagnostics.engine import DiagnosticsEngine, NetworkRequest, Route

    _, _, resolve, connect, context = transport
    first, first_retry = Wire(BASIC_407), Wire(OK)
    ip_challenge = BASIC_407.replace(
        b'Basic realm="test"',
        b'Basic realm="ip"' if separate_basic_challenge else b"Negotiate opaque",
    )
    second, second_retry = Wire(ip_challenge), Wire(OK)
    connect.side_effect = [
        (wire, ADDRESS) for wire in (first, first_retry, second, second_retry)
    ]
    context.wrap_socket.side_effect = [
        Wire(OK),
        Wire(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n192.0.2.1"),
    ]
    reader = Mock()
    reader.read_state.return_value = Mock(
        server=PROXY.proxy_url, enabled=True, bypass="", pac_url=""
    )
    provider = Mock()
    provider.authorization.side_effect = [TEST_AUTHORIZATION, "Basic dGVzdDppcA=="]
    result = DiagnosticsEngine(reader, authenticator=provider).run(
        NetworkRequest(
            Route.MANUAL_PROXY,
            "https://target.example/",
            2,
            "https://ip.example/",
            AuthenticationRequest(
                PROXY, AuthenticationPolicy(PROXY, include_external_ip=True)
            ),
        )
    )
    assert [call.args[0] for call in resolve.call_args_list] == [PROXY, PROXY]
    assert result.connectivity.authentication is Authentication.SUCCEEDED
    assert result.external_ip is not None
    assert b"Proxy-Authorization:" not in first.sent[0] + second.sent[0]
    assert b"CONNECT ip.example:443" in second.sent[0]
    assert provider.authorization.call_args_list[0].args[1].parameters == (
        ("realm", "test"),
    )
    if separate_basic_challenge:
        assert provider.authorization.call_args_list[1].args[1].parameters == (
            ("realm", "ip"),
        )
        assert b"Basic dGVzdDppcA==" in second_retry.sent[0]
        assert TEST_AUTHORIZATION.encode() not in second_retry.sent[0]
        assert result.external_ip.authentication is Authentication.SUCCEEDED
        assert result.external_ip.ip_check.outcome is Outcome.PASS
    else:
        assert provider.authorization.call_count == 1 and not second_retry.sent
        assert result.external_ip.authentication is Authentication.REQUIRED


@pytest.mark.parametrize(
    "enabled,server",
    [
        (False, PROXY.proxy_url),
        (True, "http://other.example:8080"),
        (True, "http://proxy.example:8081"),
        (True, "https://proxy.example:8080"),
    ],
    ids=["disabled", "host", "port", "scheme"],
)
@pytest.mark.parametrize(
    "change_at", ["between_probes", "before_ip_send", "before_primary_send"]
)
def test_proxy_configuration_change_blocks_credentials(
    transport, enabled, server, change_at
):
    from proxy_toggle.core.proxy import ProxyState
    from proxy_toggle.diagnostics.engine import (
        DiagnosticsEngine,
        NetworkRequest,
        Route,
        RouteIssue,
    )

    _, _, resolve, connect, context = transport
    first, primary_retry, second, ip_retry = (
        Wire(BASIC_407),
        Wire(OK),
        Wire(BASIC_407),
        Wire(OK),
    )
    connect.side_effect = [
        (wire, ADDRESS) for wire in (first, primary_retry, second, ip_retry)
    ]
    reader = Mock()
    reader.read_state.return_value = ProxyState(
        True, PROXY.proxy_url, "", "", False, False
    )
    changed = ProxyState(enabled, server, "", "", False, False)
    origin = Wire(OK)
    provider = Mock()
    ip_origin = Wire(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\n192.0.2.1")

    def wrap(*args, **kwargs):
        if context.wrap_socket.call_count == 1:
            if change_at == "between_probes":
                reader.read_state.return_value = changed
            return origin
        return ip_origin

    def authorize(*args, **kwargs):
        if (
            provider.authorization.call_count == 1
            and change_at == "before_primary_send"
        ) or (provider.authorization.call_count == 2 and change_at == "before_ip_send"):
            reader.read_state.return_value = changed
        return TEST_AUTHORIZATION

    context.wrap_socket.side_effect = wrap
    provider.authorization.side_effect = authorize
    report = DiagnosticsEngine(reader, authenticator=provider).run(
        NetworkRequest(
            Route.MANUAL_PROXY,
            "https://target.example/",
            2,
            "https://ip.example/",
            AuthenticationRequest(
                PROXY, AuthenticationPolicy(PROXY, include_external_ip=True)
            ),
        )
    )
    if change_at == "before_primary_send":
        assert not primary_retry.sent
        assert report.connectivity.https.outcome is Outcome.FAIL
        assert report.connectivity.authentication is Authentication.ROUTE_CHANGED
        assert report.external_ip is None
        assert connect.call_count == 2
    elif change_at == "between_probes":
        assert report.connectivity.https.outcome is Outcome.PASS
        assert report.external_ip is None and not second.sent
        expected = (
            RouteIssue.PROXY_ENDPOINT_CHANGED
            if enabled
            else RouteIssue.MANUAL_PROXY_DISABLED
        )
        assert report.external_ip_route_issue is expected
        assert connect.call_count == 2
    else:
        assert report.connectivity.https.outcome is Outcome.PASS
        assert b"CONNECT ip.example:443" in second.sent[0]
        assert not ip_retry.sent and ip_retry.closed
        assert report.external_ip.https.outcome is Outcome.FAIL
        assert report.external_ip.authentication is Authentication.ROUTE_CHANGED
        assert connect.call_count == 4
    assert all(call.args[0] == PROXY for call in resolve.call_args_list)


@pytest.fixture
def transport(monkeypatch):
    raw, tls = Wire(OK), Wire(OK)
    resolve = Mock(return_value=[ADDRESS])
    connect = Mock(return_value=(raw, ADDRESS))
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
    monkeypatch.setattr(network, "_connect", Mock(return_value=(raw, ADDRESS)))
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
    assert not result.basic_offered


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
        return [ADDRESS] if step == "dns" else (raw, ADDRESS)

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
