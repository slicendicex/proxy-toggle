"""Read proxy configuration and run explicitly authorized diagnostics."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from ipaddress import IPv6Address
from math import isfinite
from typing import TYPE_CHECKING, Protocol
from urllib.parse import SplitResult, urlsplit

from proxy_toggle.core.proxy import ProxyError, ProxyState
from proxy_toggle.diagnostics.probe import Endpoint, Outcome, ProbeResult, Target, probe

if TYPE_CHECKING:
    from proxy_toggle.diagnostics.auth import AuthenticationRequest, ProxyAuthenticator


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
    PROXY_ENDPOINT_CHANGED = "proxy endpoint changed"


class ConfigurationReader(Protocol):
    def read_state(self) -> ProxyState: ...


class Transport(Protocol):
    def __call__(
        self,
        target: Target,
        proxy: Endpoint | None,
        timeout: float,
        *,
        read_ip: bool,
        authentication: AuthenticationRequest | None = None,
        authenticator: ProxyAuthenticator | None = None,
    ) -> ProbeResult: ...


@dataclass(frozen=True, slots=True)
class NetworkRequest:
    """Providing a request explicitly opts in to the named route and destinations."""

    route: Route
    https_url: str = field(repr=False)
    timeout: float
    external_ip_url: str | None = field(default=None, repr=False)
    authentication: AuthenticationRequest | None = None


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
    external_ip_route_issue: RouteIssue | None = None


class DiagnosticsEngine:
    def __init__(
        self,
        reader: ConfigurationReader,
        transport: Transport = probe,
        *,
        authenticator: ProxyAuthenticator | None = None,
    ) -> None:
        self._reader = reader
        self._transport = transport
        self._authenticator = authenticator

    def manual_proxy_endpoint(self) -> Endpoint | None:
        """Return the configured supported endpoint, even while disabled."""
        return self._read_configuration()[1]

    def _current_manual_route_issue(self, expected: Endpoint) -> RouteIssue | None:
        configuration, proxy = self._read_configuration()
        issue = _manual_route_issue(configuration)
        if issue is None and proxy != expected:
            return RouteIssue.PROXY_ENDPOINT_CHANGED
        return issue

    def run(self, request: NetworkRequest | None = None) -> Report:
        target = ip_target = None
        if request is not None:
            if not isinstance(request.route, Route):
                raise ValueError("Select an explicit diagnostic route.")
            if request.authentication is not None and (
                request.route is not Route.MANUAL_PROXY or self._authenticator is None
            ):
                raise ValueError(
                    "Proxy authentication requires a manual route and authenticator."
                )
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

        primary_auth = ip_auth = None
        if request.authentication is not None:
            if proxy is None or proxy != request.authentication.proxy:
                return Report(
                    configuration,
                    route=request.route,
                    route_issue=RouteIssue.PROXY_ENDPOINT_CHANGED,
                )
            primary_auth, ip_auth = request.authentication._for_operation(
                proxy,
                external_ip=ip_target is not None,
                is_current=lambda: self._current_manual_route_issue(proxy) is None,
            )

        if primary_auth is None:
            connectivity = self._transport(
                target, proxy, request.timeout, read_ip=False
            )
        else:
            connectivity = self._transport(
                target,
                proxy,
                request.timeout,
                read_ip=False,
                authentication=primary_auth,
                authenticator=self._authenticator,
            )
        ip_result = None
        ip_issue = None
        if ip_target is not None and connectivity.https.outcome is Outcome.PASS:
            if proxy is not None:
                ip_issue = self._current_manual_route_issue(proxy)
            if ip_issue is not None:
                return Report(
                    configuration,
                    route=request.route,
                    connectivity=connectivity,
                    external_ip_route_issue=ip_issue,
                )
            if ip_auth is None:
                ip_result = self._transport(
                    ip_target, proxy, request.timeout, read_ip=True
                )
            else:
                ip_result = self._transport(
                    ip_target,
                    proxy,
                    request.timeout,
                    read_ip=True,
                    authentication=ip_auth,
                    authenticator=self._authenticator,
                )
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


def _endpoint(
    url: SplitResult, default_port: int, *, tls_proxy: bool = False
) -> Endpoint:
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
    if url.netloc.startswith("["):
        # urlsplit also accepts IPvFuture, which the socket transport cannot use.
        IPv6Address(host)
    return Endpoint(host, default_port if port is None else port, tls_proxy=tls_proxy)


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
        if url.scheme in ("http", "https") and not (
            url.path or url.query or "?" in address
        ):
            tls_proxy = url.scheme == "https"
            return _endpoint(url, 443 if tls_proxy else 80, tls_proxy=tls_proxy)
    except ValueError:
        pass
    return None


def __getattr__(name):
    if name == "ProxyAuthenticator":
        from proxy_toggle.diagnostics.auth import ProxyAuthenticator

        return ProxyAuthenticator
    raise AttributeError(name)
