"""Criteria 1 and 2: JSON values reload equal, everything else loads as a listed marker."""

import enum
import math
import re
import unicodedata
from collections import OrderedDict, namedtuple
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from steadyagent import Marker, Recorder, load_run

# Every code point, lone surrogates included, and the words the file format uses itself.
any_text = st.text(st.characters(exclude_categories=())) | st.text("\ud83d\ude00\udbff\udc00a")
marker_words = st.sampled_from(
    ["$steadyagent", "marker", "object", "text", "int", "kind", "type", "items", "parts", "hex"]
)
keys = any_text | marker_words
json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.integers(-(2**4000), 2**4000)
    | st.floats(allow_nan=False, allow_infinity=False)
    | any_text
    | marker_words,
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(keys, inner, max_size=5),
    max_leaves=25,
)


# Criterion 1 is about values without sensitive names. Hypothesis borrows words from our source, so
# it does produce some. This list is wider than the library's and does not use its code.
NAMES = re.compile(
    "pass|pwd|secret|token|key|auth|cookie|credential|csrf|xsrf|jwt|bearer|connection", re.I
)


def has_sensitive_name(value: object) -> bool:
    if isinstance(value, dict):
        return any(map(has_sensitive_name, [*value, *value.values()]))
    if isinstance(value, list):
        return any(map(has_sensitive_name, value))
    return isinstance(value, str) and bool(NAMES.search(unicodedata.normalize("NFKC", value)))


def same(left: Any, right: Any) -> bool:
    """Equal, with equal types all the way down: 1, 1.0 and True are different values."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return list(left) == list(right) and all(same(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(map(same, left, right))
    if isinstance(left, float):
        return left.hex() == float(right).hex()
    return bool(left == right)


def reload(folder: Path, value: object) -> Any:
    with Recorder(folder).run(task="t", input=value) as run:
        pass
    record = load_run(run.path)
    run.path.unlink()
    assert record.complete
    return record


@settings(max_examples=500, deadline=None)
@given(value=json_values)
@example({"$steadyagent": "marker", "kind": "not_json", "type": "bytes"})
@example({"$steadyagent": "object", "items": [["a", 1]]})
@example({"$steadyagent": {"$steadyagent": None}})
@example(["\ud83d\ude00", {"\ud83d\ude00": "a\ud83d", "\U0001f600": 1}])
@example([10**5000, -(10**5000), -0.0, 5e-324, 2**64, True, 1, 1.0])
@example("[REDACTED]")
def test_c01_json_values_reload_equal(
    tmp_path_factory: pytest.TempPathFactory, value: object
) -> None:
    assume(not has_sensitive_name(value))
    record = reload(tmp_path_factory.getbasetemp() / "c01", value)
    assert same(record.input, value)
    assert record.markers == record.redactions == ()


def test_c01_nesting_reloads_up_to_the_limit_and_is_marked_beyond_it(tmp_path: Path) -> None:
    value: Any = "bottom"
    for _ in range(100):
        value = [value]
    assert same(reload(tmp_path, value).input, value)

    for _ in range(50_000):
        value = {"k": value}
    record = reload(tmp_path, value)
    (place,) = record.markers
    assert place.marker == Marker("too_deep", "dict")
    assert len(place.path) == 101


def test_c01_shared_values_are_not_cycles(tmp_path: Path) -> None:
    shared = [1]
    assert reload(tmp_path, [shared, shared]).input == [[1], [1]]


class Text(str):
    pass


class Whole(int):
    pass


class Colour(enum.StrEnum):
    RED = "red"


class Level(enum.IntEnum):
    LOW = 1


Point = namedtuple("Point", "x")


@pytest.mark.parametrize(
    ("value", "type_name"),
    [
        (math.nan, "float"),
        (math.inf, "float"),
        (-math.inf, "float"),
        ((1, 2), "tuple"),
        ({1: "a"}, "dict"),
        ({None: "a", "b": 1}, "dict"),
        ({Text("a"): 1}, "dict"),
        (b"bytes", "bytes"),
        (bytearray(b"x"), "bytearray"),
        ({1, 2}, "set"),
        (frozenset([1]), "frozenset"),
        (Decimal("1.5"), "Decimal"),
        (Text("subclass-content"), "Text"),
        (Whole(7), "Whole"),
        (Colour.RED, "Colour"),
        (Level.LOW, "Level"),
        (Point(1), "Point"),
        (OrderedDict(a=1), "OrderedDict"),
        (1j, "complex"),
        (len, "builtin_function_or_method"),
        (int, "type"),
        (..., "ellipsis"),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_c02_values_that_are_not_json_load_as_listed_markers(
    tmp_path: Path, value: object, type_name: str
) -> None:
    record = reload(tmp_path, {"a": [0, value], "b": value})
    marker = Marker("not_json", type_name)
    assert record.input == {"a": [0, marker], "b": marker}
    assert [(p.sequence, p.path, p.marker) for p in record.markers] == [
        (0, ("steadyagent.input", "a", 1), marker),
        (0, ("steadyagent.input", "b"), marker),
    ]


def test_c02_only_the_type_name_is_stored(tmp_path: Path) -> None:
    with Recorder(tmp_path).run(task="t", input=[Text("subclass-content"), b"raw-bytes"]) as run:
        pass
    raw = run.path.read_bytes()
    assert b"subclass-content" not in raw and b"raw-bytes" not in raw


def test_c02_cycles_are_marked(tmp_path: Path) -> None:
    loop: list[object] = [1]
    loop.append(loop)
    assert reload(tmp_path, loop).input == [1, Marker("cycle", "list")]


def test_c02_values_that_grow_without_end_are_cut_with_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("steadyagent.encoding.MAX_ITEMS", 10_000)  # the real limit takes seconds
    value: list[object] = []
    for _ in range(60):
        value = [value, value]  # 2**60 lists once written out
    record = reload(tmp_path, value)
    assert {place.marker.kind for place in record.markers} == {"too_large"}


def test_c02_a_type_that_runs_code_is_not_asked_for_its_name(tmp_path: Path) -> None:
    class Meta(type):
        def _fail(cls, *_: object) -> Any:
            raise AssertionError("the recorder ran code on an unknown type")

        __eq__ = __hash__ = __instancecheck__ = _fail
        __name__ = property(_fail)

    odd = Meta("Odd", (), {})
    assert reload(tmp_path, [odd()]).input == [Marker("not_json", "Odd")]
