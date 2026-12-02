from dataclasses import replace
from unittest.mock import Mock

import pytest

from proxy_toggle.core.proxy import ProxyError, ProxyState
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
            replace(STATE, server="https://proxy.example:8080"),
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
