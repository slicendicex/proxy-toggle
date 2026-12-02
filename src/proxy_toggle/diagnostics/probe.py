"""Bounded DNS, TCP, and HTTPS probes with an explicit first hop."""

import io
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from ipaddress import ip_address
from queue import Empty, Queue
from threading import BoundedSemaphore, Thread
from time import monotonic

from proxy_toggle.diagnostics.auth import display_schemes, parse_challenges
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

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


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
    deadline.remaining()
    if isinstance(value, Exception):
        raise value
    return value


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


def _connect(addresses: list[_AddressInfo], deadline: _Deadline) -> socket.socket:
    last_error = None
    for family, kind, protocol, _, address in addresses:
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
            return connection
    deadline.remaining()
    if last_error is not None:
        raise last_error
    raise OSError("Could not connect to the selected hop.")


class _ResponseReader(io.RawIOBase):
    def __init__(self, connection: socket.socket, deadline: _Deadline) -> None:
        super().__init__()
        self._connection = connection
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        self._connection.settimeout(self._deadline.remaining())
        count = self._connection.recv_into(buffer)
        self._deadline.remaining()
        return count


def _send(connection: socket.socket, request: str, deadline: _Deadline) -> None:
    connection.settimeout(deadline.remaining())
    connection.sendall(request.encode("ascii"))
    deadline.remaining()


def _make_tls_context() -> ssl.SSLContext:
    # create_default_context() would honor SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return context


def _failure(start: float, error: Exception) -> Check:
    outcome = Outcome.TIMEOUT if isinstance(error, TimeoutError) else Outcome.FAIL
    return Check(outcome, (monotonic() - start) * 1000)


def probe(
    target: Target, proxy: Endpoint | None, timeout: float, *, read_ip: bool
) -> ProbeResult:
    """Probe a direct origin or a plain HTTP CONNECT proxy under one deadline."""
    deadline = _Deadline(timeout)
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
        connection = _connect(addresses, deadline)
        tcp = deadline.complete(start)
    except OSError as error:
        if connection is not None:
            connection.close()
        return replace(result, tcp=_failure(start, error))
    result = replace(result, tcp=tcp)

    start = monotonic()
    authority = target.endpoint.authority
    with connection:
        try:
            if proxy is not None:
                _send(
                    connection,
                    f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n",
                    deadline,
                )
                with io.BufferedReader(_ResponseReader(connection, deadline)) as stream:
                    tunnel = read_response(stream, connect=True)
                deadline.remaining()
                result = replace(result, connect_status=tunnel.status)
                if tunnel.status == 407:
                    challenges = parse_challenges(
                        tunnel.headers.get("proxy-authenticate", ())
                    )
                    schemes = display_schemes(challenges)
                    return replace(
                        result,
                        https=deadline.complete(start, Outcome.FAIL),
                        authentication=Authentication.REQUIRED,
                        authentication_schemes=schemes,
                    )
                if tunnel.status >= 300:
                    return replace(result, https=deadline.complete(start, Outcome.FAIL))
                result = replace(result, authentication=Authentication.NOT_REQUIRED)

            context = _bounded(
                _make_tls_context,
                _tls_context_slot,
                deadline,
                "proxy-toggle-tls-context",
            )
            connection.settimeout(deadline.remaining())
            with context.wrap_socket(
                connection,
                server_hostname=target.endpoint.host,
                suppress_ragged_eofs=False,
            ) as tls:
                deadline.remaining()
                request = (
                    f"GET {target.request_path} HTTP/1.1\r\nHost: {authority}\r\n"
                    "Connection: close\r\nAccept-Encoding: identity\r\n\r\n"
                )
                _send(tls, request, deadline)
                with io.BufferedReader(_ResponseReader(tls, deadline)) as stream:
                    response = read_response(stream)
                    result = replace(
                        result,
                        https=deadline.complete(start),
                        http_status=response.status,
                    )
                    if read_ip:
                        return _read_ip(stream, response, result, deadline)
                    return result
        except (OSError, InvalidResponse) as error:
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
