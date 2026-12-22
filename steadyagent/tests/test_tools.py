"""Criteria 3, 4 and 11: tools and model calls behave the same, and are recorded truthfully."""

import asyncio
import functools
import inspect
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steadyagent import NOT_RECORDED, Recorder, SteadyagentWarning, load_run

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(),
    lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner),
    max_leaves=10,
)


@given(value=json_values)
def test_c03_arguments_and_results_pass_through_unchanged(
    tmp_path_factory: pytest.TempPathFactory, value: Any
) -> None:
    recorder = Recorder(tmp_path_factory.getbasetemp() / "c03")
    received: list[object] = []

    @recorder.tool
    def echo(given: object, *, named: object) -> object:
        received.extend([given, named])
        return given

    @recorder.tool
    async def async_echo(given: object, *, named: object) -> object:
        await asyncio.sleep(0)
        received.extend([given, named])
        return given

    before = repr(value)
    with recorder.run(task="t"):
        assert echo(value, named=value) is value
        assert asyncio.run(async_echo(value, named=value)) is value
    assert all(item is value for item in received)
    assert len(received) == 4
    assert repr(value) == before


class Hostile:
    """Fails the test if the recorder calls anything on it."""

    def _fail(self, *_: object) -> Any:
        raise AssertionError("the recorder touched an object it does not know")

    __iter__ = __len__ = __repr__ = __str__ = __eq__ = __hash__ = __bool__ = _fail
    __getattr__ = __reduce__ = __copy__ = __deepcopy__ = __index__ = __float__ = _fail


def test_c03_unknown_objects_and_iterators_are_not_touched(recorder: Recorder) -> None:
    hostile = Hostile()

    @recorder.tool
    def use(thing: object, lines: Iterator[int]) -> tuple[object, list[int]]:
        return thing, list(lines)

    with recorder.run(task="t", metadata=hostile) as run:
        thing, lines = use(hostile, iter([1, 2, 3]))
    assert thing is hostile
    assert lines == [1, 2, 3]
    assert load_run(run.path).complete


@pytest.mark.parametrize(
    "error",
    [ValueError("secret text"), KeyboardInterrupt("x"), SystemExit(3), GeneratorExit()],
    ids=lambda error: type(error).__name__,
)
def test_c03_c04_failing_tools_raise_the_same_object_and_record_only_the_type(
    recorder: Recorder, error: BaseException
) -> None:
    @recorder.tool
    def fail() -> None:
        raise error

    @recorder.tool
    async def async_fail() -> None:
        raise error

    async def call() -> BaseException:
        try:
            await async_fail()
        except BaseException as caught:
            return caught
        raise AssertionError("nothing was raised")

    with recorder.run(task="t") as run:
        with pytest.raises(type(error)) as caught:
            fail()
        assert caught.value is error
        assert asyncio.run(call()) is error
        assert error.__context__ is None
    record = load_run(run.path)
    assert [c.error_type for c in record.tool_calls] == [type(error).__name__] * 2
    assert all(c.finished and c.result is NOT_RECORDED for c in record.tool_calls)
    assert b"secret text" not in run.path.read_bytes()


def test_c03_arguments_are_captured_before_the_tool_changes_them(recorder: Recorder) -> None:
    @recorder.tool
    def drain(items: list[int]) -> int:
        items.clear()
        return 0

    with recorder.run(task="t") as run:
        drain([1, 2])
    assert load_run(run.path).tool_calls[0].arguments == {"items": [1, 2]}


def test_c03_generator_functions_are_refused(recorder: Recorder) -> None:
    def generator() -> Iterator[int]:
        yield 1

    async def async_generator() -> AsyncIterator[int]:
        yield 1

    class CallableGenerator:
        def __call__(self) -> Iterator[int]:
            yield 1

    refused: list[Callable[[], object]] = [
        generator,
        async_generator,
        functools.partial(generator),
        CallableGenerator(),
    ]
    for function in refused:
        with pytest.raises(TypeError, match="generator"):
            recorder.tool(function)


def test_c03_wrong_arguments_raise_as_before_and_are_recorded(recorder: Recorder) -> None:
    @recorder.tool
    def refund(order_id: str, amount: float = 1.0) -> None: ...

    loose: Callable[..., None] = refund
    with recorder.run(task="t") as run:
        with pytest.raises(TypeError, match="ammount"):
            loose("42", ammount=10)
        with pytest.raises(TypeError, match="positional"):
            loose("42", 1.0, "extra")
    first, second = load_run(run.path).tool_calls
    assert first.arguments == {"order_id": "42", "**": {"ammount": 10}}
    assert second.arguments == {"order_id": "42", "amount": 1.0, "*": ["extra"]}
    assert first.error_type == second.error_type == "TypeError"


def test_c03_the_decorated_tool_looks_like_the_original(recorder: Recorder) -> None:
    @recorder.tool(record_result=False)
    async def look_up(order_id: str) -> str:
        """Find an order."""
        return order_id

    assert inspect.iscoroutinefunction(look_up)
    assert (look_up.__name__, look_up.__doc__) == ("look_up", "Find an order.")
    assert list(inspect.signature(look_up).parameters) == ["order_id"]


def test_methods_variadics_callables_and_builtins_can_be_tools(recorder: Recorder) -> None:
    class Shop:
        @recorder.tool
        def refund(self, order_id: str) -> str:
            return order_id

        @staticmethod
        @recorder.tool
        def ping() -> str:
            return "pong"

    @recorder.tool
    def variadic(first: int, /, *rest: int, **options: int) -> int:
        return first + sum(rest) + sum(options.values())

    class Adder:
        async def __call__(self, a: int) -> int:
            return a + 1

    with recorder.run(task="t") as run:
        assert Shop().refund("42") == "42"
        assert Shop().ping() == "pong"
        assert variadic(1, 2, 3, first=4) == 10
        assert recorder.tool(max)(1, 2) == 2
        assert asyncio.run(_await(recorder.tool(Adder())(1))) == 2
    calls = load_run(run.path).tool_calls
    assert [c.name for c in calls] == ["refund", "ping", "variadic", "max", "Adder"]
    assert calls[0].arguments["order_id"] == "42"
    assert calls[2].arguments == {"first": 1, "rest": [2, 3], "options": {"first": 4}}
    assert calls[4].result == 2


async def _await(thing: Awaitable[int]) -> int:
    return await thing


def test_staticmethod_objects_are_refused(recorder: Recorder) -> None:
    with pytest.raises(TypeError, match="under"):
        recorder.tool(staticmethod(len))


def test_capture_can_be_switched_off_per_tool(recorder: Recorder) -> None:
    @recorder.tool(record_arguments=False, record_result=False)
    def log_in(user: str) -> str:
        return "plain-session-value"

    with recorder.run(task="t") as run:
        assert log_in("alice-example") == "plain-session-value"
    record = load_run(run.path)
    (call,) = record.tool_calls
    assert (call.name, call.finished) == ("log_in", True)
    assert call.arguments is call.result is NOT_RECORDED
    assert record.complete
    raw = run.path.read_bytes()
    assert b"alice-example" not in raw and b"plain-session-value" not in raw


def test_calls_have_ids_parents_and_durations(recorder: Recorder) -> None:
    @recorder.tool
    def inner() -> None: ...

    @recorder.tool
    def outer() -> None:
        inner()

    with recorder.run(task="t") as run:
        outer()
        with run.model_call(model="fake-1") as call:
            inner()
            call.finish(output="x")
        inner()
    record = load_run(run.path)
    outer_call, nested, in_model, alone = record.tool_calls
    assert outer_call.parent_id is None
    assert nested.parent_id == outer_call.id
    assert in_model.parent_id == record.model_calls[0].id
    assert alone.parent_id is None
    assert len({c.id for c in record.tool_calls}) == 4
    assert all((c.duration_ns or 0) >= 0 for c in record.tool_calls)


def test_the_start_event_is_on_disk_before_the_tool_runs(recorder: Recorder) -> None:
    @recorder.tool
    def look() -> list[str]:
        return [call.name for call in load_run(run.path).unfinished_calls]

    with recorder.run(task="t") as run:
        assert look() == ["look"]


def test_c11_a_tool_outside_a_run_works_and_warns_once_per_tool(
    recorder: Recorder, tmp_path: Path, recwarn: pytest.WarningsRecorder
) -> None:
    @recorder.tool
    def first() -> int:
        return 1

    @recorder.tool
    async def second() -> int:
        return 2

    warnings.simplefilter("always")
    assert [first(), first(), asyncio.run(second()), asyncio.run(second())] == [1, 1, 2, 2]
    messages = [str(w.message) for w in recwarn]
    assert len(messages) == 2
    assert "first" in messages[0] and "second" in messages[1]
    assert all(w.category is SteadyagentWarning for w in recwarn)
    assert not (tmp_path / ".steadyagent").exists()


def test_c11_missing_token_counts_are_not_recorded_and_zero_is_zero(recorder: Recorder) -> None:
    with recorder.run(task="t") as run:
        with run.model_call(model="fake-1", input="hi") as call:
            call.finish(output="yo", input_tokens=0, output_tokens=None)
        with run.model_call(model="fake-1") as call:
            call.finish(
                input_tokens=12,
                output_tokens=5,
                cache_read_tokens=3,
                cache_write_tokens=2,
                response_model="fake-1b",
            )
        with run.model_call(model="fake-1"):
            pass
    first, second, third = load_run(run.path).model_calls
    assert (first.model, first.input, first.output, first.input_tokens) == ("fake-1", "hi", "yo", 0)
    for count in (first.output_tokens, first.cache_read_tokens, first.cache_write_tokens):
        assert count is NOT_RECORDED
    assert (second.input_tokens, second.output_tokens) == (12, 5)
    assert (second.cache_read_tokens, second.cache_write_tokens) == (3, 2)
    assert second.response_model == "fake-1b"
    assert second.input is second.output is NOT_RECORDED
    assert third.finished and third.input_tokens is NOT_RECORDED


@pytest.mark.parametrize("bad", [-1, True, 1.5, "12"])
def test_c11_a_count_that_is_not_a_count_is_not_recorded_and_warns(
    recorder: Recorder, bad: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    with recorder.run(task="t") as run, run.model_call(model="fake-1") as call:
        call.finish(input_tokens=bad)
    assert load_run(run.path).model_calls[0].input_tokens is NOT_RECORDED
    assert "input_tokens" in capsys.readouterr().err


def test_a_failing_model_call_is_recorded_by_type_and_raised_again(recorder: Recorder) -> None:
    error = TimeoutError("sent 4111")
    with (
        pytest.raises(TimeoutError) as caught,
        recorder.run(task="t") as run,
        run.model_call(model="fake-1"),
    ):
        raise error
    assert caught.value is error
    record = load_run(run.path)
    assert record.model_calls[0].error_type == record.error_type == "TimeoutError"
    assert b"4111" not in run.path.read_bytes()


def test_calls_that_start_after_the_run_ended_are_treated_as_outside(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    @recorder.tool
    def late() -> int:
        return 1

    with recorder.run(task="t") as run:
        wrapped = run.wrap(late)
    assert wrapped() == 1
    with run.model_call(model="fake-1") as call:
        call.finish(output="x")
    record = load_run(run.path)
    assert record.complete
    assert record.tool_calls == ()
    assert record.model_calls == ()
    assert "late" in capsys.readouterr().err


def test_a_call_that_ends_after_the_run_is_still_recorded(recorder: Recorder) -> None:
    async def main() -> Path:
        gate = asyncio.Event()

        @recorder.tool
        async def slow() -> int:
            await gate.wait()
            return 7

        with recorder.run(task="t") as run:
            task = asyncio.create_task(slow())
            await asyncio.sleep(0)
            run.finish(outcome="success")
        early = load_run(run.path)
        assert not early.complete
        assert [c.name for c in early.unfinished_calls] == ["slow"]
        gate.set()
        assert await task == 7
        return run.path

    record = load_run(asyncio.run(main()))
    assert record.complete
    assert record.tool_calls[0].result == 7


def test_nested_runs_and_other_recorders_stay_apart(recorder: Recorder, tmp_path: Path) -> None:
    other = Recorder(tmp_path / "other")

    @recorder.tool
    def mine() -> None: ...

    @other.tool
    def theirs() -> None: ...

    with recorder.run(task="outer") as outer, other.run(task="other") as inner:
        mine()
        theirs()
        with recorder.run(task="nested") as nested:
            mine()
        mine()
    counts = [len(load_run(run.path).tool_calls) for run in (outer, inner, nested)]
    assert counts == [2, 1, 1]


def test_a_model_call_finished_outside_its_block_warns(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    with recorder.run(task="t") as run:
        with run.model_call(model="fake-1") as call:
            pass
        call.finish(output="too late")
    assert load_run(run.path).model_calls[0].output is NOT_RECORDED
    assert "finish()" in capsys.readouterr().err


def test_a_model_call_block_used_twice_does_not_repeat_its_old_output(recorder: Recorder) -> None:
    with recorder.run(task="t") as run:
        block = run.model_call(model="fake-1")
        with block as call:
            call.finish(output="first", input_tokens=1)
        with block:
            pass
    first, second = load_run(run.path).model_calls
    assert (first.output, second.output) == ("first", NOT_RECORDED)
    assert first.id != second.id


@pytest.mark.parametrize("clean", [lambda value: "##", lambda value: value.upper()])
def test_c11_counts_ids_and_outcomes_are_never_cleaned_or_redacted(
    tmp_path: Path, clean: Callable[[Any], Any]
) -> None:
    recorder = Recorder(tmp_path, clean=clean)
    tool = recorder.tool(lambda: "x")
    secret = 12345678
    with recorder.run(task="t", input={"password": secret}) as run:
        with run.model_call(model="fake-1") as call:
            call.finish(output="hi", input_tokens=secret, output_tokens=5, cache_read_tokens=0)
        tool()
        run.finish(outcome="success")
    record = load_run(run.path)
    call_record = record.model_calls[0]
    assert (call_record.input_tokens, call_record.output_tokens) == (secret, 5)
    assert call_record.cache_read_tokens == 0
    assert (record.outcome, record.tool_calls[0].finished) == ("success", True)
    assert type(call_record.duration_ns) is type(record.duration_ns) is int
    assert record.complete


def test_the_cleaning_function_runs_once_for_each_value(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path, clean=lambda value: [value])
    tool = recorder.tool(lambda text: text)
    with recorder.run(task="t") as run:
        with run.model_call(model="fake-1", input="in") as call:
            call.finish(output="out", response_model="fake-1b")
        tool("a")
        run.finish(outcome="success", output="end")
    record = load_run(run.path)
    model = record.model_calls[0]
    assert (model.input, model.output, model.response_model) == (["in"], ["out"], ["fake-1b"])
    assert (record.tool_calls[0].result, record.output) == (["a"], ["end"])


def test_a_cleaning_function_may_use_tools_of_its_own_recorder(tmp_path: Path) -> None:
    def clean(value: Any) -> Any:
        with run.model_call(model="inside clean") as call:
            call.finish(output="not recorded")
        run.finish(outcome="failure", output="not recorded")
        return shorten(value)

    recorder = Recorder(tmp_path, clean=clean)

    @recorder.tool
    def shorten(value: Any) -> str:
        return str(value)[:3]

    @recorder.tool
    async def slow(value: str) -> str:
        await asyncio.sleep(0)
        return shorten(value)

    async def both() -> tuple[str, str]:
        first, second = await asyncio.gather(slow("abcdef"), slow("uvwxyz"))
        return first, second

    run = recorder.run(task="t")
    with run:
        assert asyncio.run(both()) == ("abc", "uvw")
        run.finish(outcome="success", output="output")
    record = load_run(run.path)
    assert record.complete
    assert [call.name for call in record.tool_calls] == ["slow", "slow", "shorten", "shorten"]
    assert record.model_calls == ()
    assert (record.outcome, record.output) == ("success", "out")


def test_cached_tokens_beyond_the_input_count_warn(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    with recorder.run(task="t") as run:
        with run.model_call(model="fake-1") as call:
            call.finish(input_tokens=100, cache_read_tokens=60, cache_write_tokens=40)
        with run.model_call(model="fake-1") as call:
            call.finish(cache_read_tokens=60)
        assert capsys.readouterr().err == ""
        with run.model_call(model="fake-1") as call:
            call.finish(input_tokens=10, cache_read_tokens=900)
        assert "cached" in capsys.readouterr().err
    assert load_run(run.path).model_calls[2].cache_read_tokens == 900
