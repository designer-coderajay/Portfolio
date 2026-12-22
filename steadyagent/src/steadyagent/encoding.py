"""Turn captured values into JSON and back without losing the difference between them.

Values that are not JSON become a `Marker`. In the file, markers and the few JSON values that plain
JSON cannot carry exactly are written as an object holding the key `$steadyagent`. User data that
contains that key is written in an escaped form, so the two cannot be confused.
"""

import json
import math
import re
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, NamedTuple

MAX_DEPTH = 100
MAX_ITEMS = 1_000_000

_TAG = "$steadyagent"
_CHECKSUM = b'{"steadyagent.checksum":"%08x",'
CHECKSUM_START = b'{"steadyagent.checksum":"'
_CHECKSUM_LENGTH = len(_CHECKSUM % 0)
# JSON merges a high and a low surrogate that Python keeps apart, so such text is split there.
_SURROGATE_PAIR = re.compile("(?<=[\ud800-\udbff])(?=[\udc00-\udfff])")
# Python limits decimal text to 4300 digits by default and 640 at the lowest. Hex has no limit.
_DECIMAL_LIMIT = 1 << 2000


@dataclass(frozen=True, slots=True)
class Marker:
    """Stands in for a value that was not stored.

    `kind` says why: `not_json`, `cycle`, `too_deep`, `too_large`, `redacted`, `cleaning_failed` or
    `not_captured`. `type_name` is the name of the original type, or None for a redacted value.
    """

    kind: str
    type_name: str | None = None


class RedactedText(str):
    """Text in which part of the content was replaced."""

    __slots__ = ()


class Pairs(list[Any]):
    """The keys and values of a dictionary that could not be stored, as lists of two items."""


class Opaque(NamedTuple):
    """A value stored only as a marker, with its content kept in memory to look for secrets."""

    marker: Marker
    content: Any


def type_name(value: object) -> str:
    """Name the type of a value without running any code that belongs to it."""
    return str(type.__dict__["__name__"].__get__(type(value)))


def copy_value(value: object) -> Any:
    """Copy a value, calling nothing on objects of unknown type.

    The copy holds plain JSON values, `Marker` and `Opaque`.
    """
    return _Copier().copy(value, 0)


class _Copier:
    def __init__(self) -> None:
        self._open: set[int] = set()
        self._items_left = MAX_ITEMS

    # `kind` is compared with `is`: `in` or `==` could run code from a custom metaclass.
    def copy(self, value: Any, depth: int) -> Any:
        kind = type(value)
        if value is None or kind is str or kind is bool or kind is int or kind is RedactedText:
            return value
        if kind is float:
            return value if math.isfinite(value) else Marker("not_json", "float")
        if kind is Marker:
            return value
        if kind is bytes or kind is bytearray:
            return Opaque(Marker("not_json", type_name(value)), value.decode(errors="replace"))
        if not (kind is dict or kind is list or kind is tuple or kind is set or kind is frozenset):
            return Marker("not_json", type_name(value))
        return self._copy_container(value, depth)

    def _copy_container(self, value: Any, depth: int) -> Any:
        name = type_name(value)
        if id(value) in self._open:
            return Marker("cycle", name)
        if depth >= MAX_DEPTH:
            return Marker("too_deep", name)
        if self._items_left < len(value):
            return Marker("too_large", name)
        self._items_left -= len(value) + 1
        self._open.add(id(value))
        try:
            if type(value) is not dict:
                items = [self.copy(item, depth + 1) for item in list(value)]
                return items if type(value) is list else Opaque(Marker("not_json", name), items)
            pairs = value.copy().items()  # copied in one step, in case another thread changes it
            if all(type(key) is str for key, _ in pairs):
                return {key: self.copy(item, depth + 1) for key, item in pairs}
            content = Pairs([self.copy(k, depth + 1), self.copy(v, depth + 1)] for k, v in pairs)
            return Opaque(Marker("not_json", name), content)
        finally:
            self._open.discard(id(value))


def _is_plain(text: str) -> bool:
    return text.isascii() or not _SURROGATE_PAIR.search(text)


def to_json(node: Any) -> Any:
    """Turn a redacted copy into something `json` writes and `Decoder` restores exactly."""
    kind = type(node)
    if kind is str:
        return node if _is_plain(node) else {_TAG: "text", "parts": _SURROGATE_PAIR.split(node)}
    if kind is int:
        return node if -_DECIMAL_LIMIT < node < _DECIMAL_LIMIT else {_TAG: "int", "hex": hex(node)}
    if kind is list:
        return [to_json(item) for item in node]
    if kind is dict:
        if _TAG not in node and all(type(key) is str and _is_plain(key) for key in node):
            return {key: to_json(item) for key, item in node.items()}
        return {_TAG: "object", "items": [[to_json(k), to_json(v)] for k, v in node.items()]}
    if kind is Marker:
        return {_TAG: "marker", "kind": node.kind, "type": node.type_name}
    if kind is RedactedText:
        return {_TAG: "redacted_text", "text": to_json(str(node))}
    return node


REDACTED = Marker("redacted")


@dataclass(frozen=True, slots=True)
class MarkerPlace:
    """Where a value was replaced: the event's sequence number, the path inside it, the marker."""

    sequence: int
    path: tuple[str | int, ...]
    marker: Marker


class Decoder:
    """Restore the values of one event and list every marker found in them."""

    def __init__(self, sequence: int) -> None:
        self._sequence = sequence
        self.places: list[MarkerPlace] = []

    def _found(self, path: tuple[str | int, ...], marker: Marker) -> Marker:
        self.places.append(MarkerPlace(self._sequence, path, marker))
        return marker

    def from_json(self, node: Any, path: tuple[str | int, ...]) -> Any:
        if isinstance(node, list):
            return [self.from_json(item, (*path, i)) for i, item in enumerate(node)]
        if not isinstance(node, dict):
            return node
        match node:
            case {"$steadyagent": "object", "items": items}:
                return dict(self._pairs(items, path))
            case {"$steadyagent": "text", "parts": parts}:
                return "".join(parts)
            case {"$steadyagent": "int", "hex": digits}:
                return int(digits, 16)
            case {"$steadyagent": "redacted_text", "text": text}:
                self._found(path, REDACTED)
                return self.from_json(text, path)
            case {"$steadyagent": "marker", "kind": kind, "type": name}:
                if type(kind) is not str or type(name) not in (str, type(None)):
                    raise ValueError("not a marker")
                return self._found(path, Marker(kind, name))
            case {"$steadyagent": kind}:  # written by a later version
                return self._found(path, Marker(str(kind)))
        return {key: self.from_json(item, (*path, key)) for key, item in node.items()}

    def _pairs(self, items: list[Any], path: tuple[str | int, ...]) -> Iterator[tuple[str, Any]]:
        for encoded_key, item in items:
            key = self.from_json(encoded_key, path)
            yield key, self.from_json(item, (*path, key))


def pack(event: dict[str, Any]) -> bytes:
    """Write an event as one line that starts with a checksum of the rest of it."""
    text = json.dumps(event, allow_nan=False, check_circular=False, separators=(",", ":"))
    rest = text.encode("ascii")[1:]
    return _CHECKSUM % zlib.crc32(rest) + rest + b"\n"


def unpack(line: bytes) -> dict[str, Any]:
    """Read one line without its newline. Raises ValueError if it was changed in any way."""
    rest = line[_CHECKSUM_LENGTH:]
    if line[:_CHECKSUM_LENGTH] != _CHECKSUM % zlib.crc32(rest):
        raise ValueError("checksum does not match")
    event: dict[str, Any] = json.loads(b"{" + rest)
    return event
