"""Bounded DNS, TCP, and HTTPS probes with an explicit first hop."""

import io
import re
import socket
import ssl
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from enum import StrEnum
from ipaddress import ip_address
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread
from time import monotonic

from proxy_toggle.diagnostics.auth import (
    AuthenticationRequest,
    HopProtection,
    ProxyAuthenticator,
    ProxyChallenge,
    display_schemes,
    parse_challenges,
)
from proxy_toggle.diagnostics.http_response import (
    InvalidResponse,
    Response,
    read_response,
    read_small_body,
)

type _SocketAddress = tuple[str, int] | tuple[str, int, int, int]
type _AddressInfo = tuple[int, int, int, str, _SocketAddress]


@dataclass(frozen=True, slots=True)
class Endpoint:
    host: str = field(repr=False)
    port: int
    tls_proxy: bool = False

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"

    @property
    def proxy_url(self) -> str:
        prefix = "https" if self.tls_proxy else "http"
        return f"{prefix}://{self.authority}"


@dataclass(frozen=True, slots=True)
class Target:
    endpoint: Endpoint
    request_path: str = field(repr=False)


class Outcome(StrEnum):
    SKIPPED = "skipped"
    PASS = "pass"
    FAIL = "fail"
    TIMEOUT = "timeout"


class Authentication(StrEnum):
    NOT_CHECKED = "not checked"
    NOT_APPLICABLE = "not applicable"
    NOT_REQUIRED = "not required for this tunnel"
    REQUIRED = "required"
    SUCCEEDED = "accepted for this tunnel"
    REJECTED = "rejected"
    UNAVAILABLE = "saved Basic credentials unavailable"
    ROUTE_CHANGED = "manual proxy changed or unavailable"


class _ProxyRouteChanged(OSError):
    """The configured proxy no longer matches the authorized hop."""


class ProxyReply(StrEnum):
    REACHABLE = "reachable"
    UNEXPECTED = "unexpected proxy response"
    UNVERIFIED_TLS = "proxy certificate unverified"


@dataclass(frozen=True, slots=True)
class Check:
    outcome: Outcome = Outcome.SKIPPED
    elapsed_ms: float | None = None


@dataclass(frozen=True, slots=True)
class ProbeResult:
    dns: Check = Check()
    tcp: Check = Check()
    https: Check = Check()
    ip_check: Check = Check()
    authentication: Authentication = Authentication.NOT_CHECKED
    authentication_schemes: tuple[str, ...] = ()
    connect_status: int | None = None
    http_status: int | None = None
    external_ip: str | None = field(default=None, repr=False)
    basic_offered: bool = False
    proxy_reply: ProxyReply | None = None
    proxy_response_ms: float | None = None

    @property
    def unsupported_authentication_schemes(self) -> tuple[str, ...]:
        return tuple(
            scheme for scheme in self.authentication_schemes if scheme != "basic"
        )


class _Deadline:
    def __init__(self, timeout: float) -> None:
        self.end = monotonic() + timeout

    def remaining(self) -> float:
        remaining = self.end - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def complete(self, start: float, outcome: Outcome = Outcome.PASS) -> Check:
        now = monotonic()
        if now >= self.end:
            raise TimeoutError
        return Check(outcome, (now - start) * 1000)


_resolver_slot = BoundedSemaphore(1)
_tls_context_slot = BoundedSemaphore(1)
_authorization_slot = BoundedSemaphore(1)


def _bounded[T](
    action: Callable[[], T], slot: BoundedSemaphore, deadline: _Deadline, name: str
) -> T:
    # OS calls without cancellation may finish late, but cannot accumulate workers.
    if not slot.acquire(timeout=deadline.remaining()):
        raise TimeoutError
    result: Queue[T | Exception] = Queue(maxsize=1)

    def run() -> None:
        try:
            result.put(action())
        except Exception as error:
            result.put(error)
        finally:
            slot.release()

    try:
        deadline.remaining()
        Thread(target=run, daemon=True, name=name).start()
    except TimeoutError:
        slot.release()
        raise
    except RuntimeError:
        slot.release()
        raise OSError("Could not start diagnostic worker.") from None
    try:
        value = result.get(timeout=deadline.remaining())
    except Empty:
        raise TimeoutError from None
    try:
        deadline.remaining()
        if isinstance(value, Exception):
            raise value
        return value
    finally:
        del value


def _resolve(endpoint: Endpoint, deadline: _Deadline) -> list[_AddressInfo]:
    addresses = _bounded(
        lambda: socket.getaddrinfo(
            endpoint.host, endpoint.port, type=socket.SOCK_STREAM
        ),
        _resolver_slot,
        deadline,
        "proxy-toggle-dns",
    )
    if not addresses:
        raise OSError("The selected hop did not resolve to an address.")
    return addresses


def _connect(
    addresses: list[_AddressInfo], deadline: _Deadline
) -> tuple[socket.socket, _AddressInfo]:
    last_error = None
    for candidate in addresses:
        family, kind, protocol, _, address = candidate
        deadline.remaining()
        try:
            connection = socket.socket(family, kind, protocol)
        except OSError as error:
            last_error = error
            continue
        try:
            connection.settimeout(deadline.remaining())
            connection.connect(address)
        except OSError as error:
            last_error = error
            connection.close()
        except BaseException:
            connection.close()
            raise
        else:
            return connection, candidate
    deadline.remaining()
    if last_error is not None:
        raise last_error
    raise OSError("Could not connect to the selected hop.")


class _ResponseReader(io.RawIOBase):
    def __init__(
        self, connection: socket.socket | _TunnelTLS, deadline: _Deadline
    ) -> None:
        super().__init__()
        self._connection = connection
        self._deadline = deadline
        self.received = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        self._connection.settimeout(self._deadline.remaining())
        count = self._connection.recv_into(buffer)
        self.received |= count > 0
        self._deadline.remaining()
        return count


class _TunnelTLS:
    """Run origin TLS over an already encrypted proxy socket."""

    def __init__(
        self,
        connection: ssl.SSLSocket,
        context: ssl.SSLContext,
        host: str,
        deadline: _Deadline,
    ) -> None:
        self._connection = connection
        self._deadline = deadline
        self._incoming = ssl.MemoryBIO()
        self._outgoing = ssl.MemoryBIO()
        self._tls = context.wrap_bio(
            self._incoming, self._outgoing, server_hostname=host
        )
        self._run(self._tls.do_handshake)

    def _flush(self) -> None:
        if self._outgoing.pending:
            self._connection.settimeout(self._deadline.remaining())
            self._connection.sendall(self._outgoing.read())

    def _run[T](self, operation: Callable[[], T]) -> T:
        while True:
            self._deadline.remaining()
            try:
                result = operation()
            except ssl.SSLWantReadError:
                self._flush()
                self._connection.settimeout(self._deadline.remaining())
                data = self._connection.recv(16384)
                if data:
                    self._incoming.write(data)
                elif self._incoming.eof:
                    raise ssl.SSLEOFError from None
                else:
                    self._incoming.write_eof()
            except ssl.SSLWantWriteError:
                self._flush()
            else:
                self._flush()
                self._deadline.remaining()
                return result

    def settimeout(self, timeout: float) -> None:
        self._connection.settimeout(timeout)

    def sendall(self, data: bytes) -> None:
        remaining = memoryview(data)
        while remaining:
            written = self._run(lambda: self._tls.write(remaining))
            remaining = remaining[written:]

    def recv_into(self, buffer: memoryview) -> int:
        try:
            return self._run(lambda: self._tls.read(len(buffer), buffer))
        except ssl.SSLZeroReturnError:
            return 0


def _send(
    connection: socket.socket | _TunnelTLS, request: str, deadline: _Deadline
) -> None:
    try:
        connection.settimeout(deadline.remaining())
        connection.sendall(request.encode("ascii"))
        deadline.remaining()
        return
    except Exception as error:
        # The lower-level exception can retain the encoded request.
        error.__traceback__ = None
        failure = TimeoutError if isinstance(error, TimeoutError) else OSError
    finally:
        del request
    raise failure("Could not send diagnostic request.")


def _make_tls_context() -> ssl.SSLContext:
    # create_default_context() would honor SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return context


def _failure(start: float, error: Exception) -> Check:
    outcome = Outcome.TIMEOUT if isinstance(error, TimeoutError) else Outcome.FAIL
    return Check(outcome, (monotonic() - start) * 1000)


def _verified_socket(
    stack: ExitStack,
    context: ssl.SSLContext,
    connection: socket.socket,
    host: str,
    deadline: _Deadline,
) -> ssl.SSLSocket:
    connection.settimeout(deadline.remaining())
    tls = stack.enter_context(
        context.wrap_socket(
            connection, server_hostname=host, suppress_ragged_eofs=False
        )
    )
    deadline.remaining()
    return tls


def _connect_response(
    connection: socket.socket,
    authority: str,
    deadline: _Deadline,
    authorization: str = "",
    *,
    reader: _ResponseReader | None = None,
    headers_only: bool = False,
) -> Response:
    credentials = f"Proxy-Authorization: {authorization}\r\n" if authorization else ""
    del authorization
    try:
        _send(
            connection,
            f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{credentials}\r\n",
            deadline,
        )
    finally:
        del credentials
    with io.BufferedReader(reader or _ResponseReader(connection, deadline)) as stream:
        response = read_response(stream, connect=True, headers_only=headers_only)
    deadline.remaining()
    return response


def _proxy_reply(
    connection: socket.socket, authority: str, deadline: _Deadline
) -> ProbeResult:
    reader = _ResponseReader(connection, deadline)
    start = monotonic()
    try:
        response = _connect_response(
            connection, authority, deadline, reader=reader, headers_only=True
        )
        elapsed = deadline.complete(start).elapsed_ms
    except InvalidResponse:
        return ProbeResult(
            proxy_reply=ProxyReply.UNEXPECTED if reader.received else None
        )
    valid_challenge = response.status == 407 and bool(
        parse_challenges(response.headers.get("proxy-authenticate", ()))
    )
    reply = (
        ProxyReply.REACHABLE
        if response.status < 300 or valid_challenge
        else ProxyReply.UNEXPECTED
    )
    return ProbeResult(
        proxy_reply=reply, proxy_response_ms=elapsed, connect_status=response.status
    )


def _authorization_value(
    authenticator: ProxyAuthenticator,
    proxy: Endpoint,
    challenge: ProxyChallenge,
    protection: HopProtection,
) -> str | None:
    try:
        return authenticator.authorization(proxy, challenge, protection=protection)
    except Exception:
        # Provider exceptions may contain sensitive data.
        return None


def _authenticated_connect(
    connection: socket.socket,
    authority: str,
    deadline: _Deadline,
    authenticator: ProxyAuthenticator,
    proxy: Endpoint,
    challenge: ProxyChallenge,
    protection: HopProtection,
    authentication: AuthenticationRequest,
) -> Response | None:
    authorization = _bounded(
        lambda: _authorization_value(authenticator, proxy, challenge, protection),
        _authorization_slot,
        deadline,
        "proxy-toggle-authorization",
    )
    try:
        if (
            not isinstance(authorization, str)
            or len(authorization) > 8192
            or re.fullmatch(r"Basic [A-Za-z0-9+/]+={0,2}", authorization) is None
        ):
            return None
        if authentication._is_current is not None and not _bounded(
            authentication._is_current,
            _authorization_slot,
            deadline,
            "proxy-toggle-route-check",
        ):
            raise _ProxyRouteChanged
        return _connect_response(connection, authority, deadline, authorization)
    except KeyboardInterrupt as error:
        # SSL's write frames can retain the encoded authorization header.
        error.__traceback__ = None
        error.__context__ = None
        error.__cause__ = None
        raise
    finally:
        del authorization


def probe(
    target: Target,
    proxy: Endpoint | None,
    timeout: float,
    *,
    read_ip: bool,
    authentication: AuthenticationRequest | None = None,
    authenticator: ProxyAuthenticator | None = None,
    proxy_response_only: bool = False,
) -> ProbeResult:
    """Probe a direct origin or a CONNECT proxy under one deadline."""
    if proxy_response_only and (
        proxy is None
        or read_ip
        or authentication is not None
        or authenticator is not None
    ):
        raise ValueError("Proxy reachability requires an unauthenticated proxy route.")
    deadline = _Deadline(timeout)
    allow_authentication = (
        proxy is not None
        and authentication is not None
        and authenticator is not None
        and authentication.claim(proxy)
        and (proxy.tls_proxy or authentication.policy.claim_plaintext(proxy))
    )
    result = ProbeResult(
        authentication=Authentication.NOT_APPLICABLE
        if proxy is None
        else Authentication.NOT_CHECKED
    )
    start = monotonic()
    try:
        addresses = _resolve(proxy or target.endpoint, deadline)
        dns = deadline.complete(start)
    except OSError as error:
        return replace(result, dns=_failure(start, error))
    result = replace(result, dns=dns)

    start = monotonic()
    connection = None
    try:
        connection, peer = _connect(addresses, deadline)
        tcp = deadline.complete(start)
    except OSError as error:
        if connection is not None:
            connection.close()
        return replace(result, tcp=_failure(start, error))
    result = replace(result, tcp=tcp)

    start = monotonic()
    authority = target.endpoint.authority
    with ExitStack() as stack:
        stack.enter_context(connection)
        try:
            context = None
            if proxy is not None and proxy.tls_proxy:
                context = _bounded(
                    _make_tls_context,
                    _tls_context_slot,
                    deadline,
                    "proxy-toggle-tls-context",
                )
                connection = _verified_socket(
                    stack, context, connection, proxy.host, deadline
                )

            if proxy_response_only:
                reply = _proxy_reply(connection, authority, deadline)
                return replace(reply, dns=dns, tcp=tcp)
            if proxy is not None:
                tunnel = _connect_response(connection, authority, deadline)
                result = replace(result, connect_status=tunnel.status)
                if tunnel.status == 407:
                    challenges = parse_challenges(
                        tunnel.headers.get("proxy-authenticate", ())
                    )
                    schemes = display_schemes(challenges)
                    result = replace(
                        result,
                        authentication=Authentication.REQUIRED,
                        authentication_schemes=schemes,
                        basic_offered=any(item.valid_basic for item in challenges),
                    )
                    protection = (
                        HopProtection.VERIFIED_TLS
                        if context
                        else HopProtection.PLAINTEXT_HTTP
                    )
                    challenge = next(
                        (
                            item
                            for item in challenges
                            if allow_authentication
                            and authentication is not None
                            and authentication.policy.permits(proxy, item, protection)
                        ),
                        None,
                    )
                    if (
                        challenge is None
                        or authenticator is None
                        or authentication is None
                    ):
                        return replace(
                            result, https=deadline.complete(start, Outcome.FAIL)
                        )

                    # Discard the 407 connection even when its body is incomplete.
                    stack.close()
                    connection, _ = _connect([peer], deadline)
                    stack.enter_context(connection)
                    if context is not None:
                        connection = _verified_socket(
                            stack, context, connection, proxy.host, deadline
                        )
                    authenticated = _authenticated_connect(
                        connection,
                        authority,
                        deadline,
                        authenticator,
                        proxy,
                        challenge,
                        protection,
                        authentication,
                    )
                    if authenticated is None:
                        return replace(
                            result,
                            authentication=Authentication.UNAVAILABLE,
                            https=deadline.complete(start, Outcome.FAIL),
                        )
                    tunnel = authenticated
                    result = replace(
                        result,
                        connect_status=tunnel.status,
                        authentication=(
                            Authentication.SUCCEEDED
                            if tunnel.status < 300
                            else Authentication.REJECTED
                        ),
                    )
                    if tunnel.status == 407:
                        result = replace(
                            result,
                            authentication_schemes=display_schemes(
                                parse_challenges(
                                    tunnel.headers.get("proxy-authenticate", ())
                                )
                            ),
                        )
                if tunnel.status >= 300:
                    return replace(result, https=deadline.complete(start, Outcome.FAIL))
                if result.authentication is Authentication.NOT_CHECKED:
                    result = replace(result, authentication=Authentication.NOT_REQUIRED)

            if context is None:
                context = _bounded(
                    _make_tls_context,
                    _tls_context_slot,
                    deadline,
                    "proxy-toggle-tls-context",
                )
                tls = _verified_socket(
                    stack, context, connection, target.endpoint.host, deadline
                )
            else:
                tls = _TunnelTLS(connection, context, target.endpoint.host, deadline)
            request = (
                f"GET {target.request_path} HTTP/1.1\r\nHost: {authority}\r\n"
                "Connection: close\r\nAccept-Encoding: identity\r\n\r\n"
            )
            _send(tls, request, deadline)
            with io.BufferedReader(_ResponseReader(tls, deadline)) as stream:
                response = read_response(stream)
                result = replace(
                    result, https=deadline.complete(start), http_status=response.status
                )
                if read_ip:
                    return _read_ip(stream, response, result, deadline)
                return result
        except (OSError, InvalidResponse) as error:
            if proxy_response_only:
                if isinstance(error, ssl.SSLCertVerificationError):
                    return replace(result, proxy_reply=ProxyReply.UNVERIFIED_TLS)
                return result
            if isinstance(error, _ProxyRouteChanged):
                result = replace(result, authentication=Authentication.ROUTE_CHANGED)
            return replace(result, https=_failure(start, error))


def _read_ip(
    stream: io.BufferedReader,
    response: Response,
    result: ProbeResult,
    deadline: _Deadline,
) -> ProbeResult:
    start = monotonic()
    try:
        if response.status != 200:
            raise ValueError
        body = read_small_body(stream, response, 64)
        if b"%" in body:
            raise ValueError
        address = str(ip_address(body.decode("ascii").strip()))
        ip_check = deadline.complete(start)
    except (ValueError, OSError) as error:
        return replace(result, ip_check=_failure(start, error))
    return replace(result, ip_check=ip_check, external_ip=address)
