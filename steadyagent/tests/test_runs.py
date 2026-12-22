"""Criterion 10 (outcomes and their source) and the run-level fields."""

import asyncio
import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest

from steadyagent import NOT_RECORDED, Recorder, load_run


@pytest.mark.parametrize("outcome", ["success", "failure", "unknown"])
def test_c10_reported_outcome_is_stored_with_its_source(recorder: Recorder, outcome: str) -> None:
    with recorder.run(task="Refund order 42") as run:
        run.finish(outcome=outcome, output="done")
    record = load_run(run.path)
    assert (record.outcome, record.outcome_source) == (outcome, "reported")
    assert record.output == "done"
    assert record.complete
    assert record.reasons == ()


def test_c10_exception_is_a_failure_and_is_raised_again(recorder: Recorder) -> None:
    error = LookupError("card 4111 not found")
    with pytest.raises(LookupError) as caught, recorder.run(task="t") as run:
        run.finish(outcome="success")
        raise error
    assert caught.value is error
    record = load_run(run.path)
    assert (record.outcome, record.outcome_source) == ("failure", "exception")
    assert record.error_type == "LookupError"
    assert b"4111" not in run.path.read_bytes()


@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit, asyncio.CancelledError])
def test_c10_base_exceptions_are_recorded_and_raised_again(
    recorder: Recorder, kind: type[BaseException]
) -> None:
    with pytest.raises(kind), recorder.run(task="t") as run:
        raise kind
    record = load_run(run.path)
    assert (record.outcome, record.error_type) == ("failure", kind.__name__)


def test_c10_no_finish_is_unknown_and_differs_from_a_reported_unknown(recorder: Recorder) -> None:
    with recorder.run(task="t") as run:
        pass
    record = load_run(run.path)
    assert (record.outcome, record.outcome_source) == ("unknown", "no_finish")
    assert record.complete


def test_invalid_outcome_does_not_stop_the_agent_and_is_not_guessed(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    with recorder.run(task="t") as run:
        run.finish(outcome="succes")
    record = load_run(run.path)
    assert (record.outcome, record.outcome_source) == ("unknown", "reported")
    assert "succes" in capsys.readouterr().err  # warnings are errors here, so it goes to stderr


def test_optional_fields_reload_and_missing_ones_are_not_recorded(recorder: Recorder) -> None:
    with recorder.run(
        task="t", task_id="basic", agent_version="v1", input={"a": None}, metadata=[1, 2]
    ) as run:
        run.finish(outcome="success", output=None)
    record = load_run(run.path)
    assert (record.task, record.task_id, record.agent_version) == ("t", "basic", "v1")
    assert (record.input, record.metadata, record.output) == ({"a": None}, [1, 2], None)

    with recorder.run(task="t") as run:
        run.finish(outcome="success")
    record = load_run(run.path)
    for value in (record.task_id, record.agent_version, record.input, record.metadata):
        assert value is NOT_RECORDED
    assert record.output is NOT_RECORDED
    assert not NOT_RECORDED


def test_every_event_has_version_run_id_sequence_and_utc_time(recorder: Recorder) -> None:
    with recorder.run(task="t") as run:
        pass
    lines = [json.loads(line) for line in run.path.read_bytes().splitlines()]
    assert [line["steadyagent.event"] for line in lines] == ["run_start", "run_end"]
    assert [line["steadyagent.sequence"] for line in lines] == [0, 1]
    assert {line["steadyagent.run.id"] for line in lines} == {run.id} == {run.path.stem}
    assert all(line["steadyagent.schema_version"] == "1.0" for line in lines)
    assert all(line["steadyagent.time"].endswith("+00:00") for line in lines)
    assert lines[1]["steadyagent.duration_ns"] >= 0


def test_a_run_can_be_used_once(recorder: Recorder, capsys: pytest.CaptureFixture[str]) -> None:
    with recorder.run(task="t") as run:
        pass
    before = run.path.read_bytes()
    with run:
        run.finish(outcome="success")
    assert run.path.read_bytes() == before
    assert "once" in capsys.readouterr().err


def test_entering_a_run_inside_itself_does_not_end_it(recorder: Recorder) -> None:
    with recorder.run(task="t") as run:
        with run:
            pass
        with run.model_call(model="fake-1"):
            pass
        run.finish(outcome="success")
    record = load_run(run.path)
    assert (record.outcome, len(record.model_calls)) == ("success", 1)


@pytest.mark.parametrize("field", ["task_id", "agent_version"])
def test_identifiers_that_are_not_text_are_absent_and_warn(
    recorder: Recorder, field: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two different IDs must never load as equal values, such as two equal markers."""
    for value in (uuid.uuid4(), ("refund", 1), 7, {"a": 1}):
        identifiers: dict[str, Any] = {field: value}
        with recorder.run(task="t", **identifiers) as run:
            pass
        record = load_run(run.path)
        assert getattr(record, field) is NOT_RECORDED
        assert record.markers == ()
        assert field in capsys.readouterr().err
    with recorder.run(task="t", task_id=None) as run:
        pass
    assert load_run(run.path).task_id is NOT_RECORDED
    assert capsys.readouterr().err == ""


def test_identifiers_that_hiding_or_cleaning_would_change_are_absent_and_warn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def mask(value: Any) -> Any:
        return re.sub(r"\d", "#", value) if isinstance(value, str) else value

    def fail(value: Any) -> Any:
        raise ValueError

    cases: list[tuple[Any, str, Any]] = [
        (None, "password=FAKE-NOT-REAL", NOT_RECORDED),
        (None, "for FAKE-in-input", NOT_RECORDED),
        (mask, "case-1", NOT_RECORDED),
        (fail, "case-1", NOT_RECORDED),
        (mask, "case-one", "case-one"),
        (None, "case-1", "case-1"),
    ]
    for clean, task_id, expected in cases:
        recorder = Recorder(tmp_path, clean=clean)
        with recorder.run(task="t", task_id=task_id, input={"token": "FAKE-in-input"}) as run:
            pass
        assert load_run(run.path).task_id == expected
        assert ("task_id" in capsys.readouterr().err) == (expected is NOT_RECORDED)
        assert b"FAKE" not in run.path.read_bytes()
