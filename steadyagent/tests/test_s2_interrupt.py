"""Step 2, criterion 5: Ctrl-C stops the experiment, whatever the agent does with it."""

import asyncio
import contextlib
import functools
import gc
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import child
import pytest
from test_s2_measure import run

from steadyagent import Attempt, Recorder, Result, load_result

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="signals work differently there")


@pytest.fixture(autouse=True)
def default_handler() -> Iterator[None]:
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


def ctrl_c() -> None:
    signal.raise_signal(signal.SIGINT)


def ctrl_c_after(seconds: float) -> None:
    """Press Ctrl-C while the main thread is waiting for something."""
    threading.Timer(seconds, os.kill, (os.getpid(), signal.SIGINT)).start()


def the_file(recorder: Recorder) -> Result:
    (path,) = (recorder._folder / "experiments").glob("*.jsonl")
    return load_result(path)


def check_interrupted(recorder: Recorder, err: str, decided: int, *, started: bool = True) -> None:
    """Check everything that must hold after Ctrl-C."""
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    result = the_file(recorder)
    assert str(result.path) in err
    assert result.stopped == "interrupted"
    assert result.file_complete
    assert [r.verdict for r in result.runs[:decided]] == ["passed"] * decided
    assert {r.verdict for r in result.runs[decided:]} == {"undecided"}
    assert (result.runs[decided].run_id is not None) == started
    assert {r.run_id for r in result.runs[decided + 1 :]} == {None}
    assert run(recorder, lambda attempt: None).passed == 12  # the next one works


# --- Agents that let it through, swallow it or replace it ---


def lets_it_through() -> None:
    ctrl_c()


def while_waiting() -> None:
    ctrl_c_after(0.05)
    time.sleep(20)


def swallows() -> None:
    with contextlib.suppress(BaseException):
        ctrl_c()


def replaces() -> None:
    try:
        ctrl_c()
    except BaseException:
        raise ValueError from None


def swallows_then_waits() -> None:
    swallows()
    ctrl_c_after(0.05)
    time.sleep(20)


def raises_it_without_a_signal() -> None:
    raise KeyboardInterrupt


async def async_lets_it_through() -> None:
    ctrl_c()
    await asyncio.sleep(20)


async def async_while_waiting() -> None:
    ctrl_c_after(0.05)
    await asyncio.sleep(20)


async def async_swallows() -> None:
    ctrl_c()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.sleep(20)
    await asyncio.sleep(0)


async def async_swallows_everything() -> None:
    ctrl_c_after(0.05)
    with contextlib.suppress(BaseException):
        await asyncio.sleep(20)


async def async_never_awaits_again() -> None:
    ctrl_c()


async def async_replaces() -> None:
    try:
        await async_lets_it_through()
    except asyncio.CancelledError:
        raise ValueError from None


async def async_swallows_then_blocks() -> None:
    await async_swallows()
    ctrl_c_after(0.05)
    time.sleep(20)  # blocks the loop on purpose


async def async_swallows_twice() -> None:
    await async_swallows()
    with contextlib.suppress(KeyboardInterrupt):
        ctrl_c()
    await asyncio.sleep(0)


async def async_with_a_stubborn_background_task() -> None:
    async def stubborn() -> None:
        for _ in range(3):
            try:
                await asyncio.sleep(20)
            except asyncio.CancelledError:
                ctrl_c()

    task = asyncio.create_task(stubborn())
    await asyncio.sleep(0)
    await async_lets_it_through()
    await task


async def async_raises_it_without_a_signal() -> None:
    raise KeyboardInterrupt


AGENTS: list[Callable[[], Any]] = [
    lets_it_through,
    while_waiting,
    swallows,
    replaces,
    swallows_then_waits,
    raises_it_without_a_signal,
    async_lets_it_through,
    async_while_waiting,
    async_swallows,
    async_swallows_everything,
    async_never_awaits_again,
    async_replaces,
    async_swallows_then_blocks,
    async_swallows_twice,
    async_with_a_stubborn_background_task,
    async_raises_it_without_a_signal,
]


@pytest.mark.parametrize("behaviour", AGENTS, ids=lambda agent: agent.__name__)
def test_s2_c05_ctrl_c_in_the_agent(
    recorder: Recorder, capsys: pytest.CaptureFixture[str], behaviour: Callable[[], Any]
) -> None:
    started = 0

    def is_the_one() -> bool:
        nonlocal started
        started += 1
        return started == 5

    def agent(attempt: Attempt) -> None:
        if is_the_one():
            behaviour()

    async def async_agent(attempt: Attempt) -> None:
        if is_the_one():
            await behaviour()

    begin = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run(recorder, async_agent if asyncio.iscoroutinefunction(behaviour) else agent)
    assert time.monotonic() - begin < 10
    assert started == 5
    gc.collect()  # so that asyncio reports the stubborn task now, and not when pytest ends
    check_interrupted(recorder, capsys.readouterr().err, decided=4)


@pytest.mark.parametrize("behaviour", AGENTS[:6], ids=lambda agent: agent.__name__)
@pytest.mark.parametrize("place", ["setup", "check"])
def test_s2_c05_ctrl_c_in_setup_or_check(
    recorder: Recorder,
    capsys: pytest.CaptureFixture[str],
    behaviour: Callable[[], Any],
    place: str,
) -> None:
    calls = {"setup": 0, "agent": 0, "check": 0}

    def count(name: str) -> None:
        calls[name] += 1
        if name == place and calls[name] == 5:
            behaviour()

    def check(attempt: Attempt) -> bool:
        count("check")
        return True

    with pytest.raises(KeyboardInterrupt):
        run(recorder, lambda a: count("agent"), setup=lambda: count("setup"), check=check)
    reached = place == "check"
    assert calls == {"setup": 5, "agent": 4 + reached, "check": 4 + reached}
    check_interrupted(recorder, capsys.readouterr().err, decided=4)


def test_s2_c05_ctrl_c_while_the_input_is_copied(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    class Slow:
        copies = 0

        def __deepcopy__(self, memo: object) -> "Slow":
            Slow.copies += 1
            if Slow.copies == 3:  # after the copy made before the first run
                ctrl_c()
            return self

    with pytest.raises(KeyboardInterrupt):
        run(recorder, lambda attempt: None, tasks={"a": Slow()})
    check_interrupted(recorder, capsys.readouterr().err, decided=1)


# --- While our own code is working ---


@pytest.mark.parametrize("presses", [1, 2])
@pytest.mark.parametrize(
    ("event", "decided", "started"),
    [
        ("experiment_plan", 0, False),
        ("experiment_run_start", 0, True),
        ("run_start", 0, True),
        ("run_end", 0, True),
        ("experiment_run_end", 1, False),
    ],
)
def test_s2_c05_ctrl_c_during_a_write(
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    event: str,
    decided: int,
    started: bool,
    presses: int,
) -> None:
    real, agents = os.write, 0

    def write(descriptor: int, data: bytes) -> int:
        done = real(descriptor, data)
        if f'"steadyagent.event":"{event}"'.encode() in data:
            for _ in range(presses):
                ctrl_c()
        return done

    def agent(attempt: Attempt) -> None:
        nonlocal agents
        agents += 1

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(os, "write", write)
        run(recorder, agent)
    assert agents == (event in ("run_end", "experiment_run_end"))
    if presses == 1:
        check_interrupted(recorder, capsys.readouterr().err, decided, started=started)
    else:  # the second one stops our own code too, so nobody is ever stuck in it
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
        assert the_file(recorder).undecided >= 11
        assert run(recorder, agent).passed == 12


def test_s2_c05_two_ctrl_c_end_a_cleaning_function_that_hangs(tmp_path: Path) -> None:
    """Step 1 calls it when the run starts, so not from the agent. Nobody may be stuck there."""
    cleaned = []

    def clean(value: object) -> object:
        cleaned.append(value)
        if len(cleaned) == 2:  # the first is the check that the task ID can be stored
            ctrl_c_after(0.05)
            ctrl_c_after(0.2)
            time.sleep(20)
        return value

    recorder = Recorder(tmp_path, clean=clean)
    begin = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run(recorder, lambda attempt: None, tasks={"a": 1})
    assert 0.2 < time.monotonic() - begin < 10
    assert cleaned == ["a", "a"]
    assert the_file(recorder).undecided == 4
    assert run(recorder, lambda attempt: None).passed == 12


# --- Other handlers ---


def test_s2_c05_the_same_as_asyncio_run(recorder: Recorder) -> None:
    """The first Ctrl-C cancels an async agent and the second interrupts it, as in `asyncio.run`."""
    seen: list[list[str]] = []

    async def agent(attempt: object) -> None:
        seen.append([])
        for _ in range(3):
            try:
                ctrl_c()
                await asyncio.sleep(0.001)
                seen[-1].append("nothing")
            except (asyncio.CancelledError, KeyboardInterrupt) as error:
                seen[-1].append(type(error).__name__)

    asyncio.run(agent(None))
    with pytest.raises(KeyboardInterrupt):
        run(recorder, agent)
    assert seen == [["CancelledError", "KeyboardInterrupt", "KeyboardInterrupt"]] * 2


@pytest.mark.parametrize("when", ["the loop is made", "the loop is closed"])
def test_s2_c05_ctrl_c_never_breaks_asyncio_itself(
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    when: str,
) -> None:
    """Raised there, it can leave a loop that is never closed, or one that seems to be running."""
    returned: list[str] = []
    real = asyncio.new_event_loop

    def new_loop() -> asyncio.AbstractEventLoop:
        loop = real()
        if when == "the loop is made":
            ctrl_c()
            returned.append(when)
        else:
            closing = loop.shutdown_asyncgens

            async def shutdown() -> None:
                ctrl_c()
                returned.append(when)
                await closing()

            loop.shutdown_asyncgens = shutdown  # type: ignore[method-assign]
        return loop

    started = []

    async def agent(attempt: Attempt) -> None:
        started.append(attempt)

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(asyncio.events, "new_event_loop", new_loop)
        run(recorder, agent)
    assert returned == [when]
    assert len(started) == (when == "the loop is closed")
    check_interrupted(recorder, capsys.readouterr().err, decided=0)


class OwnError(Exception):
    pass


class PressedBeforeItsFirstStep(functools.partial[Any]):
    """An async agent. Ctrl-C comes when its coroutine is made, but has not started."""

    def __call__(self, /, *args: Any, **kwargs: Any) -> Any:
        coroutine = super().__call__(*args, **kwargs)
        ctrl_c()
        return coroutine


def test_s2_c05_an_async_agent_does_not_start_after_ctrl_c(
    recorder: Recorder, capsys: pytest.CaptureFixture[str]
) -> None:
    started = []

    async def agent(attempt: Attempt) -> None:
        started.append(attempt.number)

    with pytest.raises(KeyboardInterrupt):
        run(recorder, PressedBeforeItsFirstStep(agent))
    assert started == []
    check_interrupted(recorder, capsys.readouterr().err, decided=0)


@pytest.mark.parametrize("raising", [False, True])
@pytest.mark.parametrize("place", ["agent", "async agent", "our own code"])
def test_s2_c05_a_handler_of_the_caller_still_gets_every_ctrl_c(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, raising: bool, place: str
) -> None:
    got: list[int] = []

    def handler(number: int, frame: object) -> None:
        got.append(number)
        if raising:
            raise OwnError

    def agent(attempt: Attempt) -> None:
        if attempt.number == 2 and place != "our own code":
            ctrl_c()

    async def async_agent(attempt: Attempt) -> None:
        agent(attempt)

    real = os.write

    def write(descriptor: int, data: bytes) -> int:
        if place == "our own code" and b'_run_end"' in data and not got:
            ctrl_c()
            assert got == []  # it has to wait until our work is done
        return real(descriptor, data)

    signal.signal(signal.SIGINT, handler)
    monkeypatch.setattr(os, "write", write)
    with pytest.raises((KeyboardInterrupt, OwnError)) as caught:
        run(recorder, async_agent if place == "async agent" else agent)
    # Its own error comes through only if we call it at the end. Inside a run it means "stop".
    assert (caught.type is OwnError) == (raising and place == "our own code")
    assert got == [signal.SIGINT]
    assert signal.getsignal(signal.SIGINT) is handler
    assert the_file(recorder).stopped == "interrupted"


@pytest.mark.parametrize("handler", [signal.SIG_IGN, signal.SIG_DFL, None])
def test_s2_c05_a_handler_that_cannot_be_passed_on_to_is_not_replaced(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, handler: Any
) -> None:
    """SIG_IGN means that Ctrl-C must do nothing; None that it belongs to code outside Python."""
    if handler is None:
        monkeypatch.setattr(signal, "getsignal", lambda number: None)
    else:
        signal.signal(signal.SIGINT, handler)
    replaced: list[object] = []
    monkeypatch.setattr(signal, "signal", lambda *given: replaced.append(given))

    def agent(attempt: Attempt) -> None:
        if handler is signal.SIG_IGN:
            ctrl_c()

    async def async_agent(attempt: Attempt) -> None:
        agent(attempt)

    assert run(recorder, agent).passed == 12
    assert run(recorder, async_agent).passed == 12
    assert replaced == []
    monkeypatch.undo()


@pytest.mark.parametrize("is_async", [False, True])
def test_s2_c05_off_the_main_thread_the_handler_is_never_touched(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, is_async: bool
) -> None:
    def agent(attempt: Attempt) -> None:
        attempt.run.finish("success")

    async def async_agent(attempt: Attempt) -> None:
        agent(attempt)

    chosen = async_agent if is_async else agent
    here = run(recorder, chosen)
    monkeypatch.setattr(signal, "signal", None)
    there: list[Result] = []
    thread = threading.Thread(target=lambda: there.append(run(recorder, chosen)))
    thread.start()
    thread.join()
    monkeypatch.undo()
    assert str(there[0]) == str(here)
    assert [(r.task_id, r.number, r.verdict, r.claim) for r in there[0].runs] == [
        (r.task_id, r.number, r.verdict, r.claim) for r in here.runs
    ]


def test_s2_c05_no_usable_standard_error(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    with pytest.raises(KeyboardInterrupt):
        run(recorder, lambda attempt: ctrl_c())
    assert capfd.readouterr() == ("", "")


def test_s2_c05_a_real_ctrl_c_ends_the_program(tmp_path: Path) -> None:
    code = """
import sys, time
from steadyagent import Recorder, measure
def agent(attempt):
    try:
        print("ready", flush=True)
        time.sleep(30)
    except BaseException: print("swallowed", flush=True)
recorder = Recorder(sys.argv[1])
measure(agent, setup=None, check=lambda a: True, tasks={"a": 1}, runs=5, recorder=recorder)
"""
    with child.start(code, str(tmp_path)) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == b"ready\n"
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=20)
    assert out == b"swallowed\n"
    assert process.returncode == -signal.SIGINT
    (path,) = (tmp_path / "experiments").glob("*.jsonl")
    assert str(path).encode() in err


# --- At every point ---


def test_s2_c05_a_timeout_of_the_caller_while_we_clean_up(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It interrupts the clean-up as that begins. The handler and the next measure must be fine."""

    class Interrupted(dict[Any, Any]):
        armed = True

        def get(self, *given: Any) -> Any:
            if self.armed:
                self.armed = False
                raise OwnError
            return super().get(*given)

    under_way = Interrupted()
    monkeypatch.setattr("steadyagent.experiment._under_way", under_way)
    with pytest.raises(OwnError):
        run(recorder, lambda attempt: None)
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    assert under_way == {}
    assert run(recorder, lambda attempt: None).passed == 12


@pytest.mark.parametrize(
    ("kind", "first"),
    [("ctrl-c", 1), ("ctrl-c twice", 25), ("timeout", 50), ("async ctrl-c", 75)],
)
def test_s2_c05_an_interruption_at_any_point_leaves_nothing_behind(
    tmp_path: Path, kind: str, first: int
) -> None:
    script = str(child.ROOT / "tests" / "interrupt_measure.py")
    code = "import runpy, sys; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], {}, '__main__')"
    status, out, err = child.run(code, script, kind, str(tmp_path), str(first), "100")
    assert (status, err) == (0, "")
    tried, *problems = out.strip().splitlines()
    assert problems == []
    assert int(tried) > 20
