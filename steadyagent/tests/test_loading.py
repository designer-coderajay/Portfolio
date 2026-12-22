"""Criterion 7: any lost, damaged or repeated event makes the run load as incomplete."""

import json
import random
import zlib
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from steadyagent import NOT_RECORDED, Recorder, RunLoadError, load_run


def record_sample(folder: Path) -> list[bytes]:
    recorder = Recorder(folder)

    @recorder.tool
    def refund(order_id: str) -> str:
        return "ok " + order_id

    with recorder.run(task="Refund", input="please", metadata={"n": 1}) as run:
        with run.model_call(model="fake-1", input="hi") as call:
            call.finish(output="yo", input_tokens=1)
        refund("42")
        run.finish(outcome="success", output="done")
    assert load_run(run.path).complete
    return run.path.read_bytes().splitlines(keepends=True)


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> list[bytes]:
    lines = record_sample(tmp_path_factory.mktemp("sample"))
    assert len(lines) == 6
    return lines


@pytest.fixture(scope="module")
def target(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("changed") / "run.jsonl"


def seal(event: dict[str, object]) -> bytes:
    """Write a line the way the recorder does, independently of its code."""
    rest = json.dumps(event, separators=(",", ":")).encode()[1:]
    return b'{"steadyagent.checksum":"%08x",' % zlib.crc32(rest) + rest + b"\n"


def reseal(line: bytes, **changes: object) -> bytes:
    event = json.loads(line)
    del event["steadyagent.checksum"]
    return seal(event | {key.replace("__", "."): value for key, value in changes.items()})


@pytest.mark.parametrize("index", range(6))
def test_c07_dropping_any_event(sample: list[bytes], target: Path, index: int) -> None:
    target.write_bytes(b"".join(sample[:index] + sample[index + 1 :]))
    record = load_run(target)
    assert not record.complete
    assert record.reasons
    assert (record.outcome == "interrupted") == (index == 5)


@pytest.mark.parametrize("index", range(6))
@pytest.mark.parametrize("place", ["next to it", "at the end"])
def test_c07_duplicating_any_event(
    sample: list[bytes], target: Path, index: int, place: str
) -> None:
    lines = [*sample]
    lines.insert(index if place == "next to it" else 6, sample[index])
    target.write_bytes(b"".join(lines))
    record = load_run(target)
    assert not record.complete
    assert any("more than once" in reason for reason in record.reasons)


@settings(max_examples=400, deadline=None)
@given(data=st.data())
def test_c07_changing_any_byte(sample: list[bytes], target: Path, data: st.DataObject) -> None:
    raw = bytearray(b"".join(sample))
    position = data.draw(st.integers(0, len(raw) - 1))
    raw[position] ^= data.draw(st.integers(1, 255))
    target.write_bytes(raw)
    assert not load_run(target).complete


def test_c07_swapping_events(sample: list[bytes], target: Path) -> None:
    target.write_bytes(b"".join([sample[0], sample[2], sample[1], *sample[3:]]))
    record = load_run(target)
    assert not record.complete
    assert any("order" in reason for reason in record.reasons)


def test_c07_mixing_in_an_event_from_another_run(sample: list[bytes], target: Path) -> None:
    stranger = reseal(sample[-1], steadyagent__run__id="other", steadyagent__sequence=6)
    target.write_bytes(b"".join([*sample, stranger]))
    record = load_run(target)
    assert not record.complete
    assert record.outcome == "success"
    assert any("another run" in reason for reason in record.reasons)


def test_c07_disagreeing_run_ends_are_not_a_success(sample: list[bytes], target: Path) -> None:
    second = reseal(sample[-1], steadyagent__outcome="failure", steadyagent__sequence=6)
    target.write_bytes(b"".join([*sample, second]))
    record = load_run(target)
    assert not record.complete
    assert (record.outcome, record.outcome_source) == ("unknown", NOT_RECORDED)


def test_c07_a_call_without_an_end_is_named(sample: list[bytes], target: Path) -> None:
    kept = [*sample[:4], reseal(sample[5], steadyagent__sequence=4)]
    target.write_bytes(b"".join(kept))
    record = load_run(target)
    assert not record.complete
    assert [call.name for call in record.unfinished_calls] == ["refund"]
    assert any("refund" in reason for reason in record.reasons)


def test_c07_a_call_without_a_start_is_reported(sample: list[bytes], target: Path) -> None:
    kept = [
        *sample[:3],
        *(reseal(s, steadyagent__sequence=i + 3) for i, s in enumerate(sample[4:])),
    ]
    target.write_bytes(b"".join(kept))
    record = load_run(target)
    assert not record.complete
    assert record.tool_calls[0].arguments is NOT_RECORDED
    assert record.tool_calls[0].result == "ok 42"


def test_unknown_fields_and_event_types_are_kept(sample: list[bytes], target: Path) -> None:
    extra = reseal(
        sample[0],
        steadyagent__event="blocked",
        steadyagent__sequence=5,
        steadyagent__schema_version="1.9",
        rule={"max": 100},
    )
    target.write_bytes(b"".join([*sample[:5], extra, reseal(sample[5], steadyagent__sequence=6)]))
    record = load_run(target)
    assert record.complete
    assert record.events[5]["steadyagent.event"] == "blocked"
    assert record.events[5]["rule"] == {"max": 100}


def test_unknown_major_version_is_refused(sample: list[bytes], target: Path) -> None:
    target.write_bytes(reseal(sample[0], steadyagent__schema_version="2.0"))
    with pytest.raises(RunLoadError, match="version"):
        load_run(target)


@pytest.mark.parametrize(
    "content", [b"\x89PNG\r\n\x1a\n", b"hello", b"{}\n", b"[1]\n", b"\n\n", b"null\n" * 3]
)
def test_files_that_are_not_recordings_are_refused(target: Path, content: bytes) -> None:
    target.write_bytes(content)
    with pytest.raises(RunLoadError):
        load_run(target)


def test_random_bytes_are_refused(target: Path) -> None:
    source = random.Random(7)  # noqa: S311 - test data, not security
    for _ in range(100):
        target.write_bytes(source.randbytes(source.randint(1, 300)))
        with pytest.raises(RunLoadError):
            load_run(target)


def test_sealed_lines_that_are_not_events_are_damaged(sample: list[bytes], target: Path) -> None:
    body = b"oops}"
    not_json = b'{"steadyagent.checksum":"%08x",' % zlib.crc32(body) + body + b"\n"
    no_envelope = seal({"steadyagent.run.id": 3})
    target.write_bytes(b"".join([*sample, not_json, no_envelope]))
    record = load_run(target)
    assert [reason for reason in record.reasons if "damaged" in reason] == [
        "line 7 is damaged",
        "line 8 is damaged",
    ]


def test_missing_files_and_folders_raise_the_documented_error(tmp_path: Path) -> None:
    for path in (tmp_path / "nothing.jsonl", tmp_path):
        with pytest.raises(RunLoadError) as caught:
            load_run(path)
        assert isinstance(caught.value.__cause__, OSError)


def test_c06_a_file_cut_at_any_byte_is_interrupted_or_finished(
    sample: list[bytes], target: Path
) -> None:
    """Criterion 6, the deterministic half: every possible mid-write cut."""
    raw = b"".join(sample)
    starts = {0: "", len(b"".join(sample[:2])): "fake-1", len(b"".join(sample[:4])): "refund"}
    for size in range(len(raw)):
        target.write_bytes(raw[:size])
        record = load_run(target)
        assert (record.outcome, record.complete) == ("interrupted", False), size
        if size in starts:
            assert "".join(call.name for call in record.unfinished_calls) == starts[size]
    target.write_bytes(raw)
    assert load_run(target).complete


USER_VALUES = {
    "steadyagent.task",
    "steadyagent.input",
    "steadyagent.metadata",
    "steadyagent.output",
    "steadyagent.model_call.input",
    "steadyagent.model_call.output",
    "gen_ai.request.model",
    "gen_ai.response.model",
    "gen_ai.tool.call.arguments",
    "gen_ai.tool.call.result",
}


def test_c07_known_fields_with_the_wrong_type_are_damage(
    tmp_path_factory: pytest.TempPathFactory, target: Path
) -> None:
    recorder = Recorder(tmp_path_factory.mktemp("full"))

    @recorder.tool
    def outer() -> None:
        with pytest.raises(ValueError, match="x"):
            inner()

    @recorder.tool
    def inner() -> None:
        raise ValueError("x")

    with (
        pytest.raises(KeyError),
        recorder.run(task="t", task_id="a", agent_version="b", input=1, metadata=2) as run,
    ):
        with run.model_call(model="m", input=1) as call:
            call.finish(
                output=1,
                input_tokens=9,
                output_tokens=1,
                cache_read_tokens=1,
                cache_write_tokens=1,
                response_model="m",
            )
        outer()
        raise KeyError
    lines = run.path.read_bytes().splitlines(keepends=True)
    tried = set()
    for index, line in enumerate(lines):
        event = json.loads(line)
        for field in event.keys() - {"steadyagent.checksum"}:
            for wrong in (None, True, 1, -1, 1.5, "x", [1], {"a": 1}, [], {}):
                changed = reseal(line, **{field: wrong})
                target.write_bytes(b"".join([*lines[:index], changed, *lines[index + 1 :]]))
                try:
                    record = load_run(target)
                except RunLoadError:
                    assert field == "steadyagent.schema_version"
                    continue
                if type(wrong) is not type(event[field]) and field not in USER_VALUES:
                    assert not record.complete, (field, wrong)
                    assert f"line {index + 1} is damaged" in record.reasons
                tried.add(field)
        for field in ("gen_ai.tool.call.id", "steadyagent.model_call.id", "gen_ai.tool.name"):
            if field in event:
                del event[field]
                del event["steadyagent.checksum"]
                target.write_bytes(b"".join([*lines[:index], seal(event), *lines[index + 1 :]]))
                assert not load_run(target).complete
                break
    assert len(tried) > 25


def test_c07_two_starts_of_a_run_or_a_call_are_reported(sample: list[bytes], target: Path) -> None:
    for index, word in ((0, "the run starts"), (3, "tool call")):
        extra = reseal(sample[index], steadyagent__sequence=5)
        lines = [*sample[:5], extra, reseal(sample[5], steadyagent__sequence=6)]
        target.write_bytes(b"".join(lines))
        record = load_run(target)
        assert not record.complete
        assert any(word in reason and "more than once" in reason for reason in record.reasons)
