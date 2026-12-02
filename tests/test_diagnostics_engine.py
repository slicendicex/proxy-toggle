from dataclasses import replace
from unittest.mock import Mock

import pytest

from proxy_toggle.core.proxy import ProxyError, ProxyState
from proxy_toggle.diagnostics.auth import AuthenticationPolicy, AuthenticationRequest
from proxy_toggle.diagnostics.engine import (
    DiagnosticsEngine,
    EndpointStatus,
    NetworkRequest,
    Route,
    RouteIssue,
)
from proxy_toggle.diagnostics.probe import Check, Endpoint, Outcome, ProbeResult, Target

STATE = ProxyState(
    True,
    "http=other.example:80;https=http://proxy.example:8080",
    "*.private.example",
    "https://private.example/secret.pac",
    True,
    True,
)
URL = "https://target.example/check?q=1"


@pytest.fixture
def engine():
    reader = Mock()
    reader.read_state.return_value = STATE
    transport = Mock(return_value=ProbeResult(https=Check(Outcome.PASS)))
    return DiagnosticsEngine(reader, transport), reader, transport


def test_default_run_checks_configuration_only_and_redacts_settings(engine):
    diagnostic, reader, transport = engine
    result = diagnostic.run()
    assert result.configuration.manual_enabled
    assert result.configuration.proxy_endpoint is EndpointStatus.SUPPORTED
    assert result.configuration.bypass_configured
    assert result.configuration.pac_enabled and result.configuration.pac_url_configured
    assert result.configuration.auto_detect
    assert (
        result.route is None
        and result.connectivity is None
        and result.external_ip is None
    )
    assert ".example" not in repr(result)
    assert [call[0] for call in reader.mock_calls] == ["read_state"]
    transport.assert_not_called()


@pytest.mark.parametrize(
    ("state", "issue"),
    [
        (replace(STATE, enabled=False), RouteIssue.MANUAL_PROXY_DISABLED),
        (replace(STATE, server=""), RouteIssue.PROXY_ENDPOINT_UNAVAILABLE),
        (
            replace(STATE, server="socks=proxy.example:1080"),
            RouteIssue.PROXY_ENDPOINT_UNAVAILABLE,
        ),
        (
            replace(STATE, server="http=proxy.example:8080"),
            RouteIssue.PROXY_ENDPOINT_UNAVAILABLE,
        ),
        (
            replace(STATE, server="user:secret@proxy.example:8080"),
            RouteIssue.PROXY_ENDPOINT_UNAVAILABLE,
        ),
        (
            replace(STATE, server="socks5://proxy.example:8080"),
            RouteIssue.PROXY_ENDPOINT_UNAVAILABLE,
        ),
        (None, RouteIssue.CONFIGURATION_UNAVAILABLE),
    ],
)
def test_manual_route_never_falls_back_to_direct(engine, state, issue):
    diagnostic, reader, transport = engine
    if state is None:
        reader.read_state.side_effect = ProxyError("private configuration")
    else:
        reader.read_state.return_value = state
    result = diagnostic.run(NetworkRequest(Route.MANUAL_PROXY, URL, 2))
    assert result.route is Route.MANUAL_PROXY
    assert result.route_issue is issue and result.connectivity is None
    assert "secret" not in repr(result)
    transport.assert_not_called()


def test_manual_route_uses_https_mapping_and_does_not_request_ip_by_default(engine):
    diagnostic, _, transport = engine
    result = diagnostic.run(NetworkRequest(Route.MANUAL_PROXY, URL, 2))
    transport.assert_called_once_with(
        Target(Endpoint("target.example", 443), "/check?q=1"),
        Endpoint("proxy.example", 8080),
        2,
        read_ip=False,
    )
    assert result.external_ip is None


def test_direct_route_and_external_ip_have_separate_explicit_destinations(engine):
    diagnostic, reader, transport = engine
    reader.read_state.side_effect = ProxyError("private configuration")
    result = diagnostic.run(
        NetworkRequest(
            Route.DIRECT, "https://[2001:db8::1]:8443/", 1, "https://ip.example/"
        )
    )
    assert result.configuration is None and result.route is Route.DIRECT
    assert result.external_ip is not None
    first, second = transport.call_args_list
    assert first.args == (Target(Endpoint("2001:db8::1", 8443), "/"), None, 1)
    assert first.kwargs == {"read_ip": False}
    assert second.args == (Target(Endpoint("ip.example", 443), "/"), None, 1)
    assert second.kwargs == {"read_ip": True}


def test_failed_primary_probe_skips_explicit_external_ip(engine):
    diagnostic, _, transport = engine
    transport.return_value = ProbeResult(dns=Check(Outcome.TIMEOUT))
    result = diagnostic.run(
        NetworkRequest(Route.MANUAL_PROXY, URL, 2, "https://ip.example")
    )
    assert result.external_ip is None
    assert transport.call_count == 1


@pytest.mark.parametrize(
    "plan",
    [
        NetworkRequest("system", URL, 1),
        NetworkRequest(Route.DIRECT, URL, float("inf")),
        NetworkRequest(Route.DIRECT, URL, 0),
        NetworkRequest(Route.DIRECT, URL, 31),
        NetworkRequest(Route.DIRECT, "http://target.example", 1),
        NetworkRequest(Route.DIRECT, "https://user:secret@target.example", 1),
        NetworkRequest(Route.DIRECT, "https://target.example/\r\nX-Test:bad", 1),
        NetworkRequest(Route.DIRECT, URL, 1, "https://ip.example/#fragment"),
    ],
)
def test_invalid_network_request_is_rejected_before_network(engine, plan):
    diagnostic, _, transport = engine
    with pytest.raises(ValueError) as error:
        diagnostic.run(plan)
    assert "secret" not in str(error.value)
    transport.assert_not_called()


def test_authenticated_request_pins_both_probes_and_cannot_be_replayed(
    engine,
):
    _, reader, transport = engine
    reader.read_state.return_value = replace(
        STATE, server="https=https://proxy.example"
    )
    authenticator = Mock()
    diagnostic = DiagnosticsEngine(reader, transport, authenticator=authenticator)
    proxy = diagnostic.manual_proxy_endpoint()
    assert proxy == Endpoint("proxy.example", 443, tls_proxy=True)
    request = AuthenticationRequest(proxy)
    plan = NetworkRequest(Route.MANUAL_PROXY, URL, 2, "https://ip.example", request)
    diagnostic.run(plan)
    primary, ip = transport.call_args_list
    assert primary.args[1] == ip.args[1] == proxy
    primary_auth = primary.kwargs["authentication"]
    ip_auth = ip.kwargs["authentication"]
    assert (
        primary_auth is not ip_auth
        and primary_auth is not request
        and ip_auth is not request
    )
    assert primary_auth.proxy == ip_auth.proxy == proxy
    assert (
        primary.kwargs["authenticator"] is ip.kwargs["authenticator"] is authenticator
    )
    assert not primary.kwargs["read_ip"] and ip.kwargs["read_ip"]
    transport.reset_mock()
    diagnostic.run(plan)
    assert [call.kwargs for call in transport.call_args_list] == [
        {"read_ip": False},
        {"read_ip": True},
    ]
    transport.reset_mock()
    reader.read_state.return_value = replace(STATE, server="http://proxy.example:443")
    result = diagnostic.run(
        NetworkRequest(Route.MANUAL_PROXY, URL, 2, authentication=request)
    )
    assert result.route_issue is RouteIssue.PROXY_ENDPOINT_CHANGED
    transport.assert_not_called()


@pytest.mark.parametrize(
    "consent,include_ip", [(False, True), (True, False), (True, True)]
)
def test_plaintext_external_ip_requires_explicit_consent_scope(
    engine, consent, include_ip
):
    _, reader, transport = engine
    diagnostic = DiagnosticsEngine(reader, transport, authenticator=Mock())
    proxy = diagnostic.manual_proxy_endpoint()
    policy = AuthenticationPolicy(
        proxy if consent else None, include_external_ip=include_ip
    )
    plan = NetworkRequest(
        Route.MANUAL_PROXY,
        URL,
        2,
        "https://ip.example",
        AuthenticationRequest(proxy, policy),
    )
    diagnostic.run(plan)
    primary, ip = transport.call_args_list
    assert ("authentication" in primary.kwargs) is consent
    assert ("authentication" in ip.kwargs) is (consent and include_ip)
    if consent and include_ip:
        assert primary.kwargs["authentication"].policy.plaintext_basic_opt_in == proxy
        assert ip.kwargs["authentication"].policy.plaintext_basic_opt_in == proxy
    transport.reset_mock()
    diagnostic.run(plan)
    assert [call.kwargs for call in transport.call_args_list] == [
        {"read_ip": False},
        {"read_ip": True},
    ]


def test_direct_authentication_is_rejected_before_network(engine):
    _, reader, transport = engine
    diagnostic = DiagnosticsEngine(reader, transport, authenticator=Mock())
    with pytest.raises(ValueError, match="manual route"):
        diagnostic.run(
            NetworkRequest(
                Route.DIRECT,
                URL,
                2,
                authentication=AuthenticationRequest(Endpoint("proxy.example", 80)),
            )
        )
    reader.read_state.assert_not_called()
    transport.assert_not_called()


def test_layer04_review_ipvfuture_cannot_alias_a_configured_dns_endpoint(engine):
    _, reader, transport = engine
    diagnostic = DiagnosticsEngine(reader, transport, authenticator=Mock())
    reader.read_state.return_value = replace(STATE, server="http://v1.abc:8080")
    dns_proxy = diagnostic.manual_proxy_endpoint()
    assert dns_proxy == Endpoint("v1.abc", 8080)
    reader.read_state.return_value = replace(STATE, server="http://[v1.abc]:8080")
    result = diagnostic.run(
        NetworkRequest(
            Route.MANUAL_PROXY, URL, 2, authentication=AuthenticationRequest(dns_proxy)
        )
    )
    assert result.route_issue is RouteIssue.PROXY_ENDPOINT_UNAVAILABLE
    assert diagnostic.manual_proxy_endpoint() is None
    transport.assert_not_called()
