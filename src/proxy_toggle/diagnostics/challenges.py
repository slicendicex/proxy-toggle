"""Parse proxy challenges without loading credential providers."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from proxy_toggle.diagnostics.http_response import QUOTED, TOKEN

_PARAMETER = re.compile(rf"({TOKEN})[ \t]*=[ \t]*({TOKEN}|{QUOTED})")
_HEAD = re.compile(rf"({TOKEN})(?: +(.+))?")
_TOKEN68 = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_DISPLAY_SCHEMES = {"basic", "bearer", "digest", "negotiate", "ntlm"}


@dataclass(frozen=True, slots=True)
class ProxyChallenge:
    scheme: str = field(repr=False)
    parameters: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    token68: str | None = field(default=None, repr=False)

    @property
    def valid_basic(self) -> bool:
        return (
            self.scheme == "basic"
            and self.token68 is None
            and any(name == "realm" for name, _ in self.parameters)
        )


def parse_challenges(values: Iterable[str]) -> tuple[ProxyChallenge, ...]:
    """Retain challenge data for a future authenticator, outside diagnostic reports."""
    challenges = []
    for value in values:
        group: list[str] = []
        for member in _members(value):
            if group and _PARAMETER.fullmatch(member) is None:
                if challenge := _challenge(group):
                    challenges.append(challenge)
                group = []
            group.append(member)
        if group and (challenge := _challenge(group)):
            challenges.append(challenge)
    return tuple(challenges)


def display_schemes(challenges: Iterable[ProxyChallenge]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                challenge.scheme if challenge.scheme in _DISPLAY_SCHEMES else "other"
                for challenge in challenges
            }
        )
    )


def _members(value: str) -> list[str]:
    parts = []
    start = 0
    quoted = escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == ",":
            parts.append(value[start:index].strip(" \t"))
            start = index + 1
    if quoted:
        return []
    parts.append(value[start:].strip(" \t"))
    return [part for part in parts if part]


def _challenge(group: list[str]) -> ProxyChallenge | None:
    head = _HEAD.fullmatch(group[0])
    if head is None:
        return None
    scheme = head[1].lower()
    data = head[2]
    if data is None:
        return ProxyChallenge(scheme) if len(group) == 1 and scheme != "basic" else None
    if len(group) == 1 and scheme != "basic" and _TOKEN68.fullmatch(data):
        return ProxyChallenge(scheme, token68=data)

    params: dict[str, str] = {}
    for entry in (data, *group[1:]):
        parameter = _PARAMETER.fullmatch(entry)
        if parameter is None or parameter[1].lower() in params:
            return None
        name, value = parameter.groups()
        if value.startswith('"'):
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        params[name.lower()] = value
    if scheme == "basic" and "realm" not in params:
        return None
    return ProxyChallenge(scheme, tuple(params.items()))
