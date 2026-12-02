import pytest

from proxy_toggle.diagnostics.auth import (
    AuthenticationPolicy,
    HopProtection,
    display_schemes,
    parse_challenges,
)
from proxy_toggle.diagnostics.probe import Endpoint

PROXY = Endpoint("proxy.example", 8080)


def test_challenge_contract_preserves_opaque_data_without_putting_it_in_reports():
    digest, basic, negotiate, unknown = parse_challenges(
        [
            'Digest realm="private, office", nonce="synthetic-nonce", qop="auth,auth-int", '
            'Basic realm="intranet\\"zone", charset="UTF-8"',
            "Negotiate opaque-token==, InternalScheme",
        ]
    )
    assert digest.scheme == "digest"
    assert dict(digest.parameters) == {
        "realm": "private, office",
        "nonce": "synthetic-nonce",
        "qop": "auth,auth-int",
    }
    assert dict(basic.parameters)["realm"] == 'intranet"zone'
    assert negotiate.token68 == "opaque-token==" and not negotiate.parameters
    assert display_schemes((digest, basic, negotiate, unknown)) == (
        "basic",
        "digest",
        "negotiate",
        "other",
    )
    assert "synthetic-nonce" not in repr(digest) and "opaque-token" not in repr(
        negotiate
    )


@pytest.mark.parametrize(
    "header",
    [
        "Basic @",
        "Basic",
        'Basic realm="unclosed',
        'Basic realm="one", realm="two"',
        'Basic charset="UTF-8"',
    ],
)
def test_invalid_basic_challenges_are_discarded(header):
    assert parse_challenges([header]) == ()


def test_layer04_policy_requires_verified_proxy_tls_or_endpoint_specific_plaintext_consent():
    (basic,) = parse_challenges(['Basic realm="test"'])
    plain = HopProtection.PLAINTEXT_HTTP
    tls = HopProtection.VERIFIED_TLS
    assert AuthenticationPolicy().permits(PROXY, basic, tls)
    assert not AuthenticationPolicy().permits(PROXY, basic, plain)
    exception = AuthenticationPolicy(plaintext_basic_opt_in=PROXY)
    assert exception.permits(PROXY, basic, plain)
    assert not exception.permits(Endpoint("other.example", 8080), basic, plain)
    assert not exception.permits(Endpoint("proxy.example", 8081), basic, plain)


@pytest.mark.parametrize(
    "header",
    [
        'Digest realm="test", nonce="synthetic"',
        "NTLM token==",
        "Negotiate opaque-token",
        'Bearer realm="test"',
        "Unknown",
    ],
)
def test_unsupported_schemes_are_reported_but_never_eligible(header):
    (challenge,) = parse_challenges([header])
    assert display_schemes((challenge,))
    policy = AuthenticationPolicy(plaintext_basic_opt_in=PROXY)
    for protection in HopProtection:
        assert not policy.permits(PROXY, challenge, protection)
