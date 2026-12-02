"""Read proxy configuration and run explicitly authorized diagnostics."""

import re
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from typing import Protocol
from urllib.parse import SplitResult, urlsplit

from proxy_toggle.core.proxy import ProxyError, ProxyState
from proxy_toggle.diagnostics.auth import HopProtection, ProxyChallenge
from proxy_toggle.diagnostics.probe import Endpoint, Outcome, ProbeResult, Target, probe


class Route(StrEnum):
    DIRECT = "direct"
    MANUAL_PROXY = "manual proxy"


class EndpointStatus(StrEnum):
    MISSING = "missing"
    SUPPORTED = "supported"
    UNSUPPORTED = "invalid or unsupported"


class RouteIssue(StrEnum):
    CONFIGURATION_UNAVAILABLE = "configuration unavailable"
    MANUAL_PROXY_DISABLED = "manual proxy disabled"
    PROXY_ENDPOINT_UNAVAILABLE = "proxy endpoint unavailable"


class ConfigurationReader(Protocol):
    def read_state(self) -> ProxyState: ...


class ProxyAuthenticator(Protocol):
    """Layer 04 extension point. Layer 03 never requests credentials."""

    def authorization(
        self, proxy: Endpoint, challenge: ProxyChallenge, *, protection: HopProtection
    ) -> str | None:
        """Return a sensitive value after transport policy approval, or decline."""
        ...


class Transport(Protocol):
    def __call__(
        self, target: Target, proxy: Endpoint | None, timeout: float, *, read_ip: bool
    ) -> ProbeResult: ...


@dataclass(frozen=True, slots=True)
class NetworkRequest:
    """Providing a request explicitly opts in to the named route and destinations."""

    route: Route
    https_url: str = field(repr=False)
    timeout: float
    external_ip_url: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Configuration:
    manual_enabled: bool
    proxy_endpoint: EndpointStatus
    bypass_configured: bool
    pac_enabled: bool
    pac_url_configured: bool
    auto_detect: bool


@dataclass(frozen=True, slots=True)
class Report:
    configuration: Configuration | None
    route: Route | None = None
    route_issue: RouteIssue | None = None
    connectivity: ProbeResult | None = None
    external_ip: ProbeResult | None = None


class DiagnosticsEngine:
    def __init__(
        self, reader: ConfigurationReader, transport: Transport = probe
    ) -> None:
        self._reader = reader
        self._transport = transport

    def run(self, request: NetworkRequest | None = None) -> Report:
        target = ip_target = None
        if request is not None:
            if not isinstance(request.route, Route):
                raise ValueError("Select an explicit diagnostic route.")
            if not isfinite(request.timeout) or not 0 < request.timeout <= 30:
                raise ValueError(
                    "Timeout must be greater than zero and at most 30 seconds."
                )
            target = _https_target(request.https_url)
            if request.external_ip_url is not None:
                ip_target = _https_target(request.external_ip_url)

        configuration, proxy = self._read_configuration()
        if request is None or target is None:
            return Report(configuration)
        if request.route is Route.MANUAL_PROXY:
            issue = _manual_route_issue(configuration)
            if issue is not None:
                return Report(configuration, route=request.route, route_issue=issue)
        else:
            proxy = None

        connectivity = self._transport(target, proxy, request.timeout, read_ip=False)
        ip_result = None
        if ip_target is not None and connectivity.https.outcome is Outcome.PASS:
            ip_result = self._transport(ip_target, proxy, request.timeout, read_ip=True)
        return Report(
            configuration,
            route=request.route,
            connectivity=connectivity,
            external_ip=ip_result,
        )

    def _read_configuration(self) -> tuple[Configuration | None, Endpoint | None]:
        try:
            state = self._reader.read_state()
        except ProxyError:
            return None, None
        proxy = _manual_endpoint(state.server)
        status = EndpointStatus.MISSING
        if state.server.strip():
            status = (
                EndpointStatus.SUPPORTED
                if proxy is not None
                else EndpointStatus.UNSUPPORTED
            )
        configuration = Configuration(
            manual_enabled=state.enabled,
            proxy_endpoint=status,
            bypass_configured=bool(state.bypass.strip()),
            pac_enabled=state.pac_enabled,
            pac_url_configured=bool(state.pac_url.strip()),
            auto_detect=state.auto_detect,
        )
        return configuration, proxy


def _manual_route_issue(configuration: Configuration | None) -> RouteIssue | None:
    if configuration is None:
        return RouteIssue.CONFIGURATION_UNAVAILABLE
    if not configuration.manual_enabled:
        return RouteIssue.MANUAL_PROXY_DISABLED
    if configuration.proxy_endpoint is not EndpointStatus.SUPPORTED:
        return RouteIssue.PROXY_ENDPOINT_UNAVAILABLE
    return None


def _endpoint(url: SplitResult, default_port: int) -> Endpoint:
    host = url.hostname
    port = url.port
    if (
        not host
        or url.username is not None
        or url.password is not None
        or url.netloc.endswith(":")
        or not re.fullmatch(r"[a-zA-Z0-9._:-]+", host)
        or port == 0
    ):
        raise ValueError
    return Endpoint(host, default_port if port is None else port)


def _clean_url(value: str) -> SplitResult:
    if (
        not value
        or any(not 33 <= ord(char) <= 126 for char in value)
        or "#" in value
        or "\\" in value
    ):
        raise ValueError
    return urlsplit(value)


def _https_target(value: str) -> Target:
    try:
        url = _clean_url(value)
        if url.scheme != "https":
            raise ValueError
        endpoint = _endpoint(url, 443)
    except ValueError:
        raise ValueError(
            "Provide a valid HTTPS URL without credentials or a fragment."
        ) from None
    path = url.path or "/"
    if url.query:
        path = f"{path}?{url.query}"
    return Target(endpoint, path)


def _manual_endpoint(server: str) -> Endpoint | None:
    entries = [entry.strip() for entry in server.split(";") if entry.strip()]
    if any("=" in entry for entry in entries):
        mappings = [entry.partition("=") for entry in entries]
        entries = [
            address.strip()
            for scheme, separator, address in mappings
            if separator and scheme.strip().lower() == "https"
        ]
    if len(entries) != 1:
        return None
    address = entries[0]
    try:
        url = _clean_url(address if "://" in address else f"http://{address}")
        if url.scheme == "http" and not (url.path or url.query or "?" in address):
            return _endpoint(url, 80)
    except ValueError:
        pass
    return None
