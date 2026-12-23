"""Step 2, criteria 1 to 4: what is refused, how often things are called, verdicts and claims."""

import asyncio
import contextvars
import functools
import sys
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from steadyagent import Attempt, Recorder, Result, load_run, measure

TASKS = {"a": 1, "b": 2, "c": 3}


class Boom(Exception):
    pass


class Calls:
    """An agent, a setup and a check that count how often each is called."""

    def __init__(self) -> None:
        self.log: list[str] = []

    def setup(self) -> None:
        self.log.append("setup")

    def agent(self, attempt: Attempt) -> None:
        self.log.append("agent")

    def check(self, attempt: Attempt) -> bool:
        self.log.append("check")
        return True


def run(recorder: Recorder, /, agent: Any, **changes: Any) -> Result:
    """Call `measure` with something sensible for everything not given."""
    options: dict[str, Any] = {
        "setup": None,
        "check": lambda attempt: True,
        "tasks": TASKS,
        "runs": 4,
        "recorder": recorder,
        **changes,
    }
    return measure(agent, **options)


def verdicts(result: Result) -> list[str]:
    return [run.verdict for run in result.runs]


# --- Criterion 1: refused before anything is called ---


def generator(*_: object) -> Iterator[int]:
    yield 1


async def async_generator(*_: object) -> AsyncIterator[int]:
    yield 1


async def async_function(*_: object) -> bool:
    return True


class GeneratorObject:
    def __call__(self, *_: object) -> Iterator[int]:
        yield 1


class AsyncObject:
    async def __call__(self, *_: object) -> bool:
        return True


REFUSED: dict[str, tuple[dict[str, Any], type[Exception], str]] = {
    "runs below all_of": ({"runs": 2}, ValueError, "3 tasks x 2 runs = 6 planned.*all_of=3"),
    "runs below a larger all_of": ({"all_of": 5}, ValueError, "3 tasks x 4 runs = 12 planned"),
    "no tasks": ({"tasks": {}}, ValueError, "0 tasks x 4 runs = 0 planned"),
    "over the default maximum": ({"runs": 34}, ValueError, "102 planned.*max_total_runs=100"),
    "over a given maximum": ({"max_total_runs": 11}, ValueError, "12 planned.*=11"),
    "a maximum that is too high": ({"max_total_runs": 10_001}, ValueError, "10,?000"),
    "all_of is zero": ({"all_of": 0}, ValueError, "all_of"),
    "runs is not whole": ({"runs": 4.0}, TypeError, "runs"),
    "runs is true": ({"runs": True, "all_of": 1}, TypeError, "runs"),
    "all_of is text": ({"all_of": "3"}, TypeError, "all_of"),
    "maximum is None": ({"max_total_runs": None}, TypeError, "max_total_runs"),
    "random_sample is text": ({"random_sample": "no"}, TypeError, "random_sample"),
    "tasks is a list": ({"tasks": ["a"]}, TypeError, "tasks"),
    "recorder is a folder": ({"recorder": "x"}, TypeError, "recorder must be"),
    "an input that cannot be copied": (
        {"tasks": {"a": 1, "b": threading.Lock()}},
        TypeError,
        "'b' cannot be copied",
    ),
    "agent is a generator": ({"agent": generator}, TypeError, "agent.*generator"),
    "agent is an async generator": ({"agent": async_generator}, TypeError, "agent.*generator"),
    "agent is a generator object": ({"agent": GeneratorObject()}, TypeError, "agent.*generator"),
    "agent hides a generator": (
        {"agent": functools.partial(generator, 1)},
        TypeError,
        "agent.*generator",
    ),
    "agent is not a function": ({"agent": 5}, TypeError, "agent"),
    "setup is async": ({"setup": async_function}, TypeError, "setup.*async"),
    "check is async": ({"check": async_function}, TypeError, "check.*async"),
    "check is an async object": ({"check": AsyncObject()}, TypeError, "check.*async"),
    "check is a generator": ({"check": generator}, TypeError, "check.*generator"),
    "check is None": ({"check": None}, TypeError, "check"),
}
BAD_TEXT = {
    "number": 3,
    "empty": "",
    "new line": "a\nb",
    "escape": "a\x1b[31m",
    "delete": "a\x7f",
    "text direction": "a\u202eb",
    "half a character": "a\ud800",
    "secret": "password=FAKE-hunter-2",
    "too long": "x" * 201,
}
for name, text in BAD_TEXT.items():
    error = TypeError if type(text) is int else ValueError
    REFUSED[f"task ID: {name}"] = ({"tasks": {"a": 1, text: 2}}, error, "task ID")
    REFUSED[f"version: {name}"] = ({"agent_version": text}, error, "agent_version")


@pytest.mark.parametrize("case", REFUSED)
def test_s2_c01_refused_with_no_call_at_all(recorder: Recorder, tmp_path: Path, case: str) -> None:
    changes, error, message = REFUSED[case]
    calls = Calls()
    given = {"agent": calls.agent, "setup": calls.setup, "check": calls.check, **changes}
    with pytest.raises(error, match=message) as caught:
        run(recorder, **given)
    assert calls.log == []
    assert "FAKE" not in str(caught.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("missing", ["runs", "setup", "check", "tasks", "recorder"])
def test_s2_c01_everything_shown_is_required(recorder: Recorder, missing: str) -> None:
    calls = Calls()
    options: dict[str, Any] = {
        "setup": calls.setup,
        "check": calls.check,
        "tasks": TASKS,
        "runs": 3,
        "recorder": recorder,
    }
    del options[missing]
    with pytest.raises(TypeError, match=missing):
        measure(calls.agent, **options)
    assert calls.log == []


def test_s2_c01_a_task_id_changed_by_the_cleaning_function(tmp_path: Path) -> None:
    calls = Calls()
    recorder = Recorder(tmp_path, clean=lambda value: "x" if value == "b" else value)
    with pytest.raises(ValueError, match="task ID"):
        run(recorder, calls.agent, check=calls.check)
    assert calls.log == []


def test_s2_c01_an_unwritable_file(tmp_path: Path) -> None:
    calls = Calls()
    (tmp_path / "file").write_text("not a folder")
    for folder in (tmp_path / "file", "/proc/steadyagent"):
        with pytest.raises(OSError):
            run(Recorder(folder), calls.agent, check=calls.check, setup=calls.setup)
    assert calls.log == []


def test_s2_c01_a_running_event_loop(recorder: Recorder) -> None:
    calls = Calls()

    async def notebook() -> Result:
        with pytest.raises(RuntimeError, match=r"asyncio\.to_thread"):
            run(recorder, calls.agent, check=calls.check, setup=calls.setup)
        assert calls.log == []
        return await asyncio.to_thread(run, recorder, calls.agent)

    assert asyncio.run(notebook()).passed == 12


def test_s2_c01_a_nested_measure(recorder: Recorder) -> None:
    inner = Calls()

    def agent(attempt: Attempt) -> None:
        with pytest.raises(RuntimeError, match="under way"):
            run(recorder, inner.agent, check=inner.check, setup=inner.setup)
        with pytest.raises(RuntimeError, match="under way"):
            asyncio.run(asyncio.to_thread(run, recorder, inner.agent, check=inner.check))

    assert run(recorder, agent).passed == 12
    assert inner.log == []
    assert run(recorder, inner.agent).passed == 12


# --- Criterion 2: how often, in what order, and nothing leaks ---


def fail(attempt: Attempt) -> None:
    raise Boom


def exits(attempt: Attempt) -> None:
    sys.exit(1)


@pytest.mark.parametrize("ending", [lambda attempt: None, fail, exits])
@pytest.mark.parametrize("is_async", [False, True])
def test_s2_c02_every_task_once_then_every_task_again(
    recorder: Recorder, ending: Callable[[Attempt], None], is_async: bool
) -> None:
    seen: list[tuple[str, int, int]] = []

    def agent(attempt: Attempt) -> None:
        seen.append((attempt.task_id, attempt.number, attempt.input))
        ending(attempt)

    async def async_agent(attempt: Attempt) -> None:
        await asyncio.sleep(0)
        agent(attempt)

    result = run(recorder, async_agent if is_async else agent)
    expected = [(task, number, TASKS[task]) for number in (1, 2, 3, 4) for task in "abc"]
    assert seen == expected
    assert [(r.task_id, r.number) for r in result.runs] == [case[:2] for case in expected]


COLOUR = contextvars.ContextVar("COLOUR", default="none")


@pytest.mark.parametrize("is_async", [False, True])
def test_s2_c02_nothing_leaks_between_runs(recorder: Recorder, is_async: bool) -> None:
    def setup() -> str:
        before = COLOUR.get()
        COLOUR.set("setup")
        return before

    def agent(attempt: Attempt) -> None:
        assert (attempt.state, COLOUR.get()) == ("caller", "setup")
        assert attempt.input == {"list": [1]}
        attempt.input["list"].append(2)
        COLOUR.set("agent")

    async def async_agent(attempt: Attempt) -> None:
        agent(attempt)

    def check(attempt: Attempt) -> bool:
        return bool(attempt.input == {"list": [1, 2]})

    tasks = {"a": {"list": [1]}, "b": {"list": [1]}}
    token = COLOUR.set("caller")
    try:
        chosen = async_agent if is_async else agent
        assert run(recorder, chosen, setup=setup, check=check, tasks=tasks).passed == 8
        assert COLOUR.get() == "caller"
    finally:
        COLOUR.reset(token)
    assert tasks == {"a": {"list": [1]}, "b": {"list": [1]}}


def test_s2_c02_setup_agent_and_check_share_one_state(recorder: Recorder) -> None:
    worlds: list[object] = []

    def setup() -> list[str]:
        worlds.append(object())
        return []

    def agent(attempt: Attempt) -> str:
        attempt.state.append("paid")
        return attempt.task_id.upper()

    def check(attempt: Attempt) -> bool:
        assert not load_run(attempt.run.path).unfinished_calls
        assert load_run(attempt.run.path).outcome == "unknown"  # the Step 1 run has ended
        return bool(attempt.state == ["paid"] and attempt.output == attempt.task_id.upper())

    assert run(recorder, agent, setup=setup, check=check).passed == 12
    assert len(worlds) == 12


# --- Criterion 3: verdicts ---


async def async_agent(attempt: Attempt) -> str:
    return "done"


class FailsToCopy:
    """Can be copied once, when it is checked before the first run, but not again."""

    copies = 0

    def __deepcopy__(self, memo: object) -> "FailsToCopy":
        FailsToCopy.copies += 1
        if FailsToCopy.copies > 1:
            raise Boom
        return self


def raises(error: BaseException) -> Callable[..., Any]:
    def function(*_: object) -> None:
        raise error

    return function


async def raises_async(attempt: Attempt) -> None:
    raise TimeoutError


async def cancels_itself(attempt: Attempt) -> None:
    raise asyncio.CancelledError


GOES_ON: dict[str, tuple[dict[str, Any], str, str | None]] = {
    "check is true": ({}, "passed", None),
    "check is false": ({"check": lambda attempt: False}, "failed", None),
    "agent raises": ({"agent": raises(Boom("x"))}, "failed", "Boom"),
    "agent times out": ({"agent": raises(TimeoutError())}, "failed", "TimeoutError"),
    "agent exits": ({"agent": raises(SystemExit(0))}, "failed", "SystemExit"),
    "async agent": ({"agent": async_agent}, "passed", None),
    "async agent as an object": ({"agent": AsyncObject()}, "passed", None),
    "async agent raises": ({"agent": raises_async}, "failed", "TimeoutError"),
    "async agent is cancelled": ({"agent": cancels_itself}, "failed", "CancelledError"),
}


@pytest.mark.parametrize("case", GOES_ON)
def test_s2_c03_verdicts_that_go_on(recorder: Recorder, case: str) -> None:
    changes, verdict, error_type = GOES_ON[case]
    checked: list[int] = []

    def check(attempt: Attempt) -> object:
        checked.append(attempt.number)
        return changes.get("check", lambda _: True)(attempt)

    result = run(recorder, **{"agent": lambda attempt: None, **changes, "check": check})
    assert verdicts(result) == [verdict] * 12
    assert {r.error_type for r in result.runs} == {error_type}
    assert len(checked) == (12 if error_type is None else 0)
    assert result.stopped is None
    assert result.file_complete
    assert all(r.record_complete for r in result.runs)
    assert load_run(next((recorder._folder / "runs").glob("*.jsonl"))).error_type == error_type


class Hostile(Exception):
    """Looking at its class with `isinstance` runs this, and fails."""

    @property
    def __class__(self) -> Any:
        raise Boom

    @__class__.setter
    def __class__(self, value: Any) -> None: ...


def numpy_true() -> object:
    """What `np.float64(1.0) >= 0.5` returns: an object of the type `numpy.bool`."""
    return type("bool", (), {"__module__": "numpy"})()


def fails_the_test(attempt: Attempt) -> None:
    pytest.fail("no")


@pytest.mark.parametrize(
    ("agent", "name"),
    [
        (raises(BaseExceptionGroup("g", [KeyboardInterrupt()])), "BaseExceptionGroup"),
        (fails_the_test, "Failed"),
        (raises(type("E" * 300, (Exception,), {})()), "E" * 200),
    ],
)
def test_s2_c03_errors_whose_handling_is_only_documented(
    recorder: Recorder, agent: Callable[..., Any], name: str
) -> None:
    result = run(recorder, agent)
    assert (verdicts(result), result.runs[0].error_type) == (["failed"] * 12, name)


def test_s2_c03_an_error_that_hides_its_class(recorder: Recorder) -> None:
    result = run(recorder, raises(Hostile()))
    assert (verdicts(result), result.runs[0].error_type) == (["failed"] * 12, "Hostile")
    assert run(recorder, lambda attempt: None, setup=lambda: Hostile()).passed == 12


def test_s2_c03_a_numpy_answer_is_explained(recorder: Recorder) -> None:
    result = run(recorder, lambda attempt: None, check=lambda attempt: numpy_true())
    assert "check returned numpy.bool, not True or False. Use bool(...)" in str(result.stopped)
    other = run(recorder, lambda attempt: None, check=lambda attempt: None)
    assert "bool(" not in str(other.stopped)


STOPS: dict[str, tuple[dict[str, Any], int, str | None, str]] = {
    # what changes, how often the agent is called, error type, reason
    "copying raises": ({"tasks": {"a": FailsToCopy()}}, 0, "Boom", "copying the input raised Boom"),
    "setup raises": ({"setup": raises(Boom())}, 0, "Boom", "setup raised Boom"),
    "setup exits": ({"setup": raises(SystemExit())}, 0, "SystemExit", "setup raised SystemExit"),
    "setup is async after all": ({"setup": lambda: async_function()}, 0, None, "setup returned"),
    "check raises": ({"check": raises(Boom())}, 1, "Boom", "check raised Boom"),
    "check fails to assert": ({"check": raises(AssertionError())}, 1, "AssertionError", "check"),
    "check returns 1": ({"check": lambda attempt: 1}, 1, None, "check returned int"),
    "check returns yes": ({"check": lambda attempt: "yes"}, 1, None, "check returned str"),
    "check returns None": ({"check": lambda attempt: None}, 1, None, "check returned NoneType"),
    "check returns an awaitable": (
        {"check": lambda attempt: async_function()},
        1,
        None,
        "check returned coroutine",
    ),
    "agent hides an async one": (
        {"agent": lambda attempt: async_agent(attempt)},
        1,
        None,
        "the agent returned coroutine",
    ),
    "agent hides a generator": ({"agent": lambda a: generator(a)}, 1, None, "returned generator"),
    "agent hides an async generator": (
        {"agent": lambda a: async_generator(a)},
        1,
        None,
        "returned async_generator",
    ),
}


@pytest.mark.parametrize("case", STOPS)
def test_s2_c03_verdicts_that_stop(recorder: Recorder, case: str) -> None:
    changes, calls, error_type, reason = STOPS[case]
    FailsToCopy.copies = 0
    called: list[str] = []

    def agent(attempt: Attempt) -> object:
        called.append(attempt.task_id)
        return changes.get("agent", lambda _: None)(attempt)

    result = run(recorder, **{"tasks": {"a": 1, "b": 2}, **changes, "agent": agent})
    assert len(called) == calls
    assert set(verdicts(result)) == {"undecided"}
    assert len(result.runs) == 4 * len(result.task_ids)
    assert result.runs[0].error_type == error_type
    assert {r.error_type for r in result.runs[1:]} == {None}
    assert result.runs[0].run_id is not None
    assert {r.run_id for r in result.runs[1:]} == {None}
    assert result.runs[0].record_complete is (True if calls else None)
    assert reason in str(result.stopped)
    assert "run 1 of a" in str(result.stopped)
    assert f"Stopped early: {result.stopped}" in str(result)


def test_s2_c03_a_stop_keeps_the_runs_before_it(recorder: Recorder) -> None:
    def check(attempt: Attempt) -> bool:
        if (attempt.task_id, attempt.number) == ("b", 2):
            raise Boom
        return attempt.task_id == "a"

    result = run(recorder, lambda attempt: None, check=check)
    assert verdicts(result) == ["passed", "failed", "failed", "passed"] + ["undecided"] * 8
    assert (result.passed, result.failed, result.undecided) == (2, 2, 8)
    counts = {name: (t.passed, t.failed, t.undecided) for name, t in result.tasks.items()}
    assert counts == {"a": (2, 0, 2), "b": (0, 1, 3), "c": (0, 1, 3)}


def test_s2_c03_an_incomplete_record_is_shown_and_changes_no_verdict(recorder: Recorder) -> None:
    release = threading.Event()
    threads: list[threading.Thread] = []

    @recorder.tool
    def slow() -> None:
        release.wait(10)

    def agent(attempt: Attempt) -> None:
        if attempt.number == 1:
            threads.append(threading.Thread(target=attempt.run.wrap(slow)))
            threads[-1].start()
            while not load_run(attempt.run.path).tool_calls:
                pass

    try:
        result = run(recorder, agent)
    finally:
        release.set()
        for thread in threads:
            thread.join()
    assert result.passed == 12
    assert [r.record_complete for r in result.runs] == [False] * 3 + [True] * 9
    assert "3 runs have an incomplete record" in str(result)


# --- Criterion 4: claims ---


def finish(*outcomes: str, then: BaseException | None = None) -> Callable[[Attempt], None]:
    def agent(attempt: Attempt) -> None:
        for outcome in outcomes:
            attempt.run.finish(outcome)
        if then is not None:
            raise then

    return agent


CLAIMS: dict[str, tuple[Callable[[Attempt], None], str | None]] = {
    "none": (finish(), None),
    "unknown": (finish("unknown"), None),
    "success": (finish("success"), "success"),
    "failure": (finish("failure"), "failure"),
    "the last counts": (finish("success", "failure"), "failure"),
    "taken back": (finish("success", "unknown"), None),
    "success, then raises": (finish("success", then=Boom()), "success"),
    "failure, then exits": (finish("failure", then=SystemExit()), "failure"),
}


@pytest.mark.parametrize("case", CLAIMS)
@pytest.mark.parametrize("answer", [True, False])
def test_s2_c04_claims_never_change_the_verdict(
    recorder: Recorder, case: str, answer: bool
) -> None:
    agent, claim = CLAIMS[case]
    result = run(recorder, agent, check=lambda attempt: answer)
    assert {r.claim for r in result.runs} == {claim}
    raised = "then" in case
    assert set(verdicts(result)) == {"passed" if answer and not raised else "failed"}
    assert result.runs[0].error_type == (None if not raised else result.runs[0].error_type)


def test_s2_c04_always_claiming_success_but_failing_scores_zero(recorder: Recorder) -> None:
    result = run(recorder, finish("success"), check=lambda attempt: False)
    assert result.these_tasks.success.estimate == 0
    assert "Claimed success but failed: 12 of 12 claims of success." in str(result)


def test_s2_c04_claiming_failure_but_passing_scores_everything(recorder: Recorder) -> None:
    result = run(recorder, finish("failure"))
    assert result.these_tasks.success.estimate == 1
    assert "Claimed success but failed: 0 of 0 claims of success." in str(result)


def test_s2_c04_run_claim_is_the_outcome_last_given(recorder: Recorder) -> None:
    with recorder.run(task="t") as step_1_run:
        assert step_1_run.claim is None
        for outcome in ("success", "unknown", "failure"):
            step_1_run.finish(outcome)
            assert step_1_run.claim == outcome
    assert step_1_run.claim == "failure"


def test_s2_c04_a_claim_made_in_another_run_is_not_ours_and_that_shows(
    recorder: Recorder, tmp_path: Path
) -> None:
    def agent(attempt: Attempt) -> None:
        with recorder.run(task="own", task_id="own") as own:
            own.finish("success")

    result = run(recorder, agent)
    assert {r.claim for r in result.runs} == {None}
    assert "No run made a claim" in str(result)
    assert "attempt.run.finish" in str(result)
    assert Counter(verdicts(result)) == {"passed": 12}


def test_s2_c04_tools_of_another_recorder_warn_and_are_not_recorded(
    recorder: Recorder, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = Recorder(tmp_path / "other")
    tool = other.tool(lambda: 1)
    result = run(recorder, lambda attempt: tool() and None)
    assert result.passed == 12
    assert capsys.readouterr().err.count("outside a run") == 1
