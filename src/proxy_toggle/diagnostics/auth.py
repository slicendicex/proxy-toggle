"""Proxy challenge data and the Layer 04 credential transport policy."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock
from typing import TYPE_CHECKING, Protocol
from unicodedata import normalize

from proxy_toggle.diagnostics.challenges import (
    ProxyChallenge as ProxyChallenge,
)
from proxy_toggle.diagnostics.challenges import (
    display_schemes as display_schemes,
)
from proxy_toggle.diagnostics.challenges import (
    parse_challenges as parse_challenges,
)

if TYPE_CHECKING:
    from proxy_toggle.diagnostics.probe import Endpoint


class HopProtection(StrEnum):
    PLAINTEXT_HTTP = "plaintext HTTP proxy hop"
    VERIFIED_TLS = "certificate-validated TLS proxy hop"


@dataclass(frozen=True, slots=True)
class AuthenticationPolicy:
    """An endpoint-specific, request-local plaintext exception requires informed consent."""

    plaintext_basic_opt_in: Endpoint | None = field(default=None, repr=False)
    include_external_ip: bool = False
    _plaintext_claim: Lock = field(
        default_factory=Lock, init=False, repr=False, compare=False
    )

    def claim_plaintext(self, proxy: Endpoint) -> bool:
        """Consume the exact-hop consent for one probe."""
        return self.plaintext_basic_opt_in == proxy and self._plaintext_claim.acquire(
            blocking=False
        )

    def permits(
        self, proxy: Endpoint, challenge: ProxyChallenge, protection: HopProtection
    ) -> bool:
        if not challenge.valid_basic:
            return False
        return protection is HopProtection.VERIFIED_TLS or (
            protection is HopProtection.PLAINTEXT_HTTP
            and self.plaintext_basic_opt_in == proxy
        )


@dataclass(frozen=True, slots=True)
class AuthenticationRequest:
    """Authorize Basic for one diagnostic operation on an exact proxy."""

    proxy: Endpoint = field(repr=False)
    policy: AuthenticationPolicy = field(default_factory=AuthenticationPolicy)
    _claim: Lock = field(default_factory=Lock, init=False, repr=False, compare=False)
    _is_current: Callable[[], bool] | None = field(
        default=None, repr=False, compare=False, kw_only=True
    )

    def claim(self, proxy: Endpoint) -> bool:
        """Consume this request's authorization for one probe."""
        return self.proxy == proxy and self._claim.acquire(blocking=False)

    def _for_operation(
        self, proxy: Endpoint, *, external_ip: bool, is_current: Callable[[], bool]
    ) -> tuple[AuthenticationRequest | None, AuthenticationRequest | None]:
        if not self.claim(proxy):
            return None, None
        if not proxy.tls_proxy and not self.policy.claim_plaintext(proxy):
            return None, None
        # Each probe still consumes its own exact-hop grant before testing CONNECT.
        primary = AuthenticationRequest(
            proxy,
            AuthenticationPolicy(
                plaintext_basic_opt_in=None if proxy.tls_proxy else proxy
            ),
            _is_current=is_current,
        )
        if external_ip and (proxy.tls_proxy or self.policy.include_external_ip):
            return primary, AuthenticationRequest(
                proxy,
                AuthenticationPolicy(
                    plaintext_basic_opt_in=None if proxy.tls_proxy else proxy
                ),
                _is_current=is_current,
            )
        return primary, None


class ProxyAuthenticator(Protocol):
    def authorization(
        self, proxy: Endpoint, challenge: ProxyChallenge, *, protection: HopProtection
    ) -> str | None:
        """Return a sensitive value after transport policy approval, or decline."""
        ...


class CredentialError(RuntimeError):
    """A credential could not be validated or accessed."""


@dataclass(frozen=True, slots=True)
class BasicCredentials:
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not self.username
            or ":" in self.username
            or any(
                ord(char) < 32 or ord(char) == 127
                for char in self.username + self.password
            )
        ):
            raise CredentialError("Enter a valid Basic username and password.")


class CredentialReader(Protocol):
    def read(self, proxy: Endpoint) -> BasicCredentials | None: ...


class CredentialStore(CredentialReader, Protocol):
    def save(self, proxy: Endpoint, credential: BasicCredentials) -> None: ...
    def delete(self, proxy: Endpoint) -> None: ...


class StoredBasicAuthenticator:
    def __init__(self, store: CredentialReader) -> None:
        self._store = store

    def authorization(
        self, proxy: Endpoint, challenge: ProxyChallenge, *, protection: HopProtection
    ) -> str | None:
        if challenge.scheme != "basic":
            return None
        credential = self._store.read(proxy)
        if credential is None:
            return None
        user_pass = f"{credential.username}:{credential.password}"
        charset = dict(challenge.parameters).get("charset", "")
        try:
            data = (
                normalize("NFC", user_pass).encode("utf-8")
                if charset.lower() == "utf-8"
                else user_pass.encode("ascii")
            )
        except UnicodeError:
            return None
        return "Basic " + b64encode(data).decode("ascii")
