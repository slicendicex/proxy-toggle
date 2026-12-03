"""Bounded HTTP/1 response framing for diagnostic requests."""

import re
from dataclasses import dataclass, field
from typing import BinaryIO

TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
QUOTED = r'"(?:[\t\x20\x21\x23-\x5b\x5d-\x7e\x80-\xff]|\\[\t\x20-\x7e\x80-\xff])*"'
_FIELD = re.compile(rf"({TOKEN}):[\t ]*([\t\x20-\x7e\x80-\xff]*)".encode("ascii"))
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-5][0-9]{2}) [\t\x20-\x7e\x80-\xff]*")
_CHUNK = re.compile(
    rf"([0-9a-fA-F]+)(?:[ \t]*;[ \t]*{TOKEN}(?:[ \t]*=[ \t]*(?:{TOKEN}|{QUOTED}))?)*".encode(
        "ascii"
    )
)
_TRANSFER_CODING = re.compile(
    rf"[ 	]*({TOKEN})"
    rf"((?:[ 	]*;[ 	]*{TOKEN}[ 	]*=[ 	]*(?:{TOKEN}|{QUOTED}))*)"
    r"[ 	]*(,|\Z)"
)
_MAX_LINE = 8192
_MAX_FIELDS = 64
_MAX_INTERIM = 8


class InvalidResponse(ValueError):
    """An invalid, incomplete, or unsupported HTTP response."""


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    headers: dict[str, list[str]] = field(repr=False)
    length: int | None
    chunked: bool
    body_allowed: bool = True


def _line(stream: BinaryIO) -> bytes:
    line = stream.readline(_MAX_LINE + 1)
    if len(line) > _MAX_LINE or not line.endswith(b"\r\n"):
        raise InvalidResponse("Incomplete or oversized HTTP line.")
    return line[:-2]


def _headers(stream: BinaryIO) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for _ in range(_MAX_FIELDS + 1):
        line = _line(stream)
        if not line:
            return fields
        match = _FIELD.fullmatch(line)
        if match is None:
            raise InvalidResponse("Invalid HTTP field.")
        name = match[1].decode("ascii").lower()
        fields.setdefault(name, []).append(match[2].decode("latin-1").strip(" \t"))
    raise InvalidResponse("Too many HTTP fields.")


def _transfer_codings(fields: list[str]) -> list[str]:
    codings = []
    for value in fields:
        offset = 0
        while True:
            match = _TRANSFER_CODING.match(value, offset)
            if match is None:
                raise InvalidResponse("Invalid HTTP transfer coding list.")
            coding, parameters, separator = match.groups()
            coding = coding.lower()
            if coding == "chunked" and parameters:
                raise InvalidResponse("Chunked transfer coding has parameters.")
            codings.append(coding)
            if not separator:
                break
            offset = match.end()
    if "chunked" in codings[:-1]:
        raise InvalidResponse("Chunked must appear only as the final transfer coding.")
    return codings


def _framing(
    headers: dict[str, list[str]], *, headers_only: bool = False
) -> tuple[int | None, bool]:
    transfer = headers.get("transfer-encoding")
    lengths = headers.get("content-length")
    if transfer is not None:
        if lengths is not None:
            raise InvalidResponse("Conflicting HTTP transfer framing.")
        codings = (
            _transfer_codings(transfer)
            if headers_only
            else [value.lower() for value in transfer]
        )
        if not headers_only and codings != ["chunked"]:
            raise InvalidResponse("Invalid or unsupported HTTP transfer framing.")
        return None, codings[-1] == "chunked"
    if lengths is None:
        return None, False
    values = [value.strip(" \t") for field in lengths for value in field.split(",")]
    if any(not re.fullmatch(r"[0-9]+", value) for value in values):
        raise InvalidResponse("Invalid HTTP content length.")
    normalized = {value.lstrip("0") for value in values}
    if len(normalized) != 1:
        raise InvalidResponse("Invalid HTTP content length.")
    (digits,) = normalized
    if len(digits) > 19:
        raise InvalidResponse("Unsupported HTTP content length.")
    return int(digits or "0"), False


def read_response(
    stream: BinaryIO, *, connect: bool = False, headers_only: bool = False
) -> Response:
    for _ in range(_MAX_INTERIM + 1):
        line = _line(stream)
        match = _STATUS.fullmatch(line)
        if match is None:
            raise InvalidResponse("Invalid HTTP status line.")
        status = int(match[1])
        headers = _headers(stream)
        if status == 101:
            raise InvalidResponse("HTTP protocol switching is unsupported.")
        if status >= 200:
            # A successful CONNECT starts a tunnel at the end of the header block.
            if connect and status < 300:
                length, chunked = None, False
            else:
                if (
                    headers_only
                    and line.startswith(b"HTTP/1.0")
                    and "transfer-encoding" in headers
                ):
                    raise InvalidResponse("Transfer-Encoding requires HTTP/1.1.")
                length, chunked = _framing(headers, headers_only=headers_only)
            return Response(
                status, headers, length, chunked, body_allowed=not headers_only
            )
    raise InvalidResponse("Too many interim HTTP responses.")


def _read_exact(stream: BinaryIO, count: int) -> bytes:
    data = stream.read(count)
    if len(data) != count:
        raise InvalidResponse("Incomplete HTTP body.")
    return data


def read_small_body(stream: BinaryIO, response: Response, limit: int) -> bytes:
    if not response.body_allowed:
        raise InvalidResponse("Response body unavailable in headers-only mode.")
    if response.chunked:
        return _read_chunks(stream, limit)
    if response.length is not None:
        if response.length > limit:
            raise InvalidResponse("HTTP body is too large.")
        return _read_exact(stream, response.length)
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise InvalidResponse("HTTP body is too large.")
    return data


def _read_chunks(stream: BinaryIO, limit: int) -> bytes:
    body = bytearray()
    while True:
        match = _CHUNK.fullmatch(_line(stream))
        if match is None:
            raise InvalidResponse("Invalid HTTP chunk size.")
        size = int(match[1], 16)
        if size == 0:
            trailers = _headers(stream)
            if "content-length" in trailers or "transfer-encoding" in trailers:
                raise InvalidResponse("Framing fields are forbidden in HTTP trailers.")
            return bytes(body)
        if size > limit - len(body):
            raise InvalidResponse("HTTP body is too large.")
        body.extend(_read_exact(stream, size))
        if _read_exact(stream, 2) != b"\r\n":
            raise InvalidResponse("Missing HTTP chunk delimiter.")
