"""Criterion 3 and 9: an agent's own signal timeout must reach the agent, not the recorder."""

import contextvars
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import child
import pytest

from steadyagent import Recorder, load_run

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs SIGALRM")


class TimeUp(Exception):
    pass


class TimeUpAsValue(ValueError):
    """The recorder has its own handlers for ValueError and OSError."""


ERRORS = [TimeUp, TimeUpAsValue, TimeoutError]
ERRORS_BY_NAME = ["TimeUp", "TimeUpAsValue", "TimeoutError", "KeyboardInterrupt"]


@pytest.fixture(autouse=True)
def restore_handler() -> Iterator[None]:
    before = signal.getsignal(signal.SIGALRM)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, before)


def handler_kinds(error: type[Exception]) -> list[Any]:
    def plain(number: int, frame: object) -> None:
        raise error

    def star(*_: object) -> None:
        raise error

    class Handler:
        def __call__(self, number: int, frame: object) -> None:
            self.fail()

        def fail(self) -> None:
            raise error

    def rest(number: int, *others: object) -> None:
        raise error

    return [plain, star, Handler(), rest]


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("kind", [0, 1, 2, 3])
@pytest.mark.parametrize(
    "place",
    ["recorder.copy_value", "recorder.pack", "recorder.type_name", "redaction.json.loads"],
)
def test_c03_a_signal_during_recording_reaches_the_agent(
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
    kind: int,
    place: str,
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(error)[kind])

    @recorder.tool
    def tool(text: str) -> str:
        return text

    @recorder.tool
    def after() -> None: ...

    def interrupted(function: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **options: Any) -> Any:
            signal.raise_signal(signal.SIGALRM)
            return function(*args, **options)

        return call

    module, name = place.split(".", 1)
    target = f"steadyagent.{module}.{name}"
    original = {"json.loads": __import__("json").loads}.get(name) or getattr(
        sys.modules[f"steadyagent.{module}"], name
    )
    with recorder.run(task="t") as run:
        with monkeypatch.context() as patch:
            patch.setattr(target, interrupted(original))
            if name == "type_name":  # only used once something already went wrong
                patch.setattr("steadyagent.recorder.copy_value", None)
            with pytest.raises(error):
                tool('{"key": 1}')
            with pytest.raises(error), run.model_call(model="m", input='{"key": 1}'):
                pass
        after()
        run.finish(outcome="success")
    record = load_run(run.path)
    assert record.tool_calls[-1].name == "after"
    assert record.tool_calls[-1].parent_id is None
    assert not record.complete


def test_c03_a_signal_while_the_folder_is_made_reaches_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(TimeoutError)[0])

    def rename(*_: object) -> None:
        signal.raise_signal(signal.SIGALRM)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(TimeoutError), Recorder(tmp_path / "x").run(task="t"):
        raise AssertionError("the block must not start")
    assert list((tmp_path / "x").iterdir()) == []


# In its own process: Hypothesis adds a garbage collector callback, and Python itself discards any
# exception that a signal handler raises while one of those is running.
TIMER = """
import random, signal, sys
from steadyagent import Recorder

class TimeUp(Exception): pass
fired = []
def handler(number, frame):
    fired.append(number)
    raise TimeUp

signal.signal(signal.SIGALRM, handler)
source, raised = random.Random(5), 0
recorder = Recorder(sys.argv[1])
echo = recorder.tool(lambda rows: rows)
rows = [{"id": number, "text": "a: b", "n": 2.5} for number in range(100)]
with recorder.run(task="t"):
    for _ in range(1000):
        try:
            signal.setitimer(signal.ITIMER_REAL, source.uniform(0.0002, 0.003))
            echo(rows)
            signal.setitimer(signal.ITIMER_REAL, 0)
        except TimeUp:
            raised += 1
print(len(fired), raised)
"""


def test_c03_a_real_timer_is_never_swallowed(tmp_path: Path) -> None:
    code, out, err = child.run(TIMER, str(tmp_path))
    assert code == 0, err
    fired, raised = map(int, out.split())
    assert fired > 100
    assert raised == fired


def test_c09_an_error_of_the_recorder_itself_still_never_escapes(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also inside a signal handler, where a frame of the handler is on the stack."""
    results: list[int] = []
    tool = recorder.tool(lambda: 1)

    def handler(number: int, frame: object) -> None:
        results.append(tool())

    signal.signal(signal.SIGALRM, handler)

    def broken(*_: object) -> int:
        raise TimeoutError

    with recorder.run(task="t"):
        monkeypatch.setattr(os, "write", broken)
        signal.raise_signal(signal.SIGALRM)
        results.append(tool())
        monkeypatch.undo()
    assert results == [1, 1]


def test_c09_a_cleaning_function_that_looks_at_the_stack_is_not_taken_for_a_handler(
    tmp_path: Path,
) -> None:
    def clean(value: Any) -> Any:
        caller = sys._getframe(1)
        raise RuntimeError(caller.f_lineno)

    recorder = Recorder(tmp_path, clean=clean)
    assert recorder.tool(lambda: 1)() == 1
    with recorder.run(task="t") as run:
        assert recorder.tool(lambda: 1)() == 1
    assert load_run(run.path).markers


@pytest.mark.parametrize("clean", ["plain", "clean"])
@pytest.mark.parametrize("error", ["TimeUp", "TimeUpAsValue", "TimeoutError", "KeyboardInterrupt"])
def test_c03_c06_an_interruption_anywhere_is_passed_on_and_never_hides_a_loss(
    tmp_path: Path, error: str, clean: str
) -> None:
    """Also: whatever was interrupted, the next run in the same thread is recorded in full."""
    script = str(child.ROOT / "tests" / "interrupt_everywhere.py")
    # Every 24th place, and other ones for each case, so together they are close to each other.
    first = 1 + 6 * ERRORS_BY_NAME.index(error) + 3 * (clean == "clean")
    result = subprocess.run(  # noqa: S603 - our own interpreter and code
        [sys.executable, script, error, clean, str(tmp_path), str(first), "24"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    tried, *problems = result.stdout.split("\n", 1)
    assert int(tried) > 30
    assert problems == ["\n"]


def test_a_context_that_outlives_the_cleaning_function_does_not_silence_a_later_run(
    tmp_path: Path,
) -> None:
    """A background task that `clean` starts keeps a copy of the context it was started in."""
    contexts: list[contextvars.Context] = []

    def clean(value: Any) -> Any:
        contexts.append(contextvars.copy_context())
        return value

    recorder = Recorder(tmp_path, clean=clean)
    tool = recorder.tool(lambda: 1)
    with recorder.run(task="first"):
        pass

    def later() -> Path:
        with recorder.run(task="later") as run:
            tool()
            with run.model_call(model="m"):
                pass
            run.finish("success")
        return run.path

    record = load_run(contexts[0].run(later))
    assert (record.outcome, len(record.tool_calls), len(record.model_calls)) == ("success", 1, 1)


def test_c03_a_signal_while_a_tool_is_decorated_reaches_the_agent(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(TimeUp)[0])
    monkeypatch.setattr(
        "steadyagent.recorder.inspect.signature", lambda _: signal.raise_signal(signal.SIGALRM)
    )
    with pytest.raises(TimeUp):
        recorder.tool(lambda: 1)


@pytest.mark.parametrize("error", [TimeUpAsValue, TimeoutError])
def test_c03_a_signal_while_a_path_is_checked_reaches_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(error)[0])

    def interrupted(*_: object, **__: object) -> None:
        signal.raise_signal(signal.SIGALRM)

    for name in ("stat", "mkdir", "getcwd"):
        with monkeypatch.context() as patch, pytest.raises(error):
            patch.setattr(os, name, interrupted)
            with Recorder("x" if name == "getcwd" else tmp_path / "x").run(task="t"):
                raise AssertionError("the block must not start")


@pytest.mark.parametrize("error", [TimeUp, KeyboardInterrupt])
def test_c10_a_signal_inside_finish_is_not_a_reported_success(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(error)[0])
    with recorder.run(task="t") as run, monkeypatch.context() as patch, pytest.raises(error):
        patch.setattr(
            "steadyagent.recorder.copy_value", lambda _: signal.raise_signal(signal.SIGALRM)
        )
        run.finish("success", output="done")
    record = load_run(run.path)
    assert (record.outcome, record.outcome_source) == ("unknown", "no_finish")
    assert not record.complete


@pytest.mark.parametrize("place", ["run", "model call", "tool"])
def test_c08_a_signal_just_as_a_scope_begins_does_not_leave_the_scope_open(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    signal.signal(signal.SIGALRM, handler_kinds(TimeUp)[0])
    scope = sys.modules["steadyagent.recorder"]._current

    class Interrupted:
        """The alarm arrives as the first `set` returns."""

        get, armed = scope.get, True

        def set(self, value: object) -> None:
            scope.set(value)
            if self.armed:
                self.armed = False
                signal.raise_signal(signal.SIGALRM)

    tool = recorder.tool(lambda: 1)

    def interrupt() -> None:
        monkeypatch.setattr("steadyagent.recorder._current", Interrupted())

    if place == "run":
        interrupt()
        with pytest.raises(TimeUp), recorder.run(task="t"):
            raise AssertionError("the block must not start")
        with pytest.warns(match="outside a run"):
            tool()
        return
    with recorder.run(task="t") as run:
        interrupt()
        with pytest.raises(TimeUp):
            if place == "tool":
                tool()
            else:
                with run.model_call(model="m"):
                    raise AssertionError("the block must not start")
        tool()
    record = load_run(run.path)
    assert record.tool_calls[-1].parent_id is None
    assert not record.complete
