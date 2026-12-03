"""Layer 04 credential retry for development diagnostics."""

import re
import socket
from threading import BoundedSemaphore

from proxy_toggle.diagnostics.auth import (
    AuthenticationRequest,
    HopProtection,
    ProxyAuthenticator,
)
from proxy_toggle.diagnostics.challenges import ProxyChallenge
from proxy_toggle.diagnostics.http_response import Response
from proxy_toggle.diagnostics.probe import (
    Endpoint,
    _bounded,
    _connect_response,
    _Deadline,
    _ProxyRouteChanged,
)

_authorization_slot = BoundedSemaphore(1)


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


def authenticated_connect(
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
