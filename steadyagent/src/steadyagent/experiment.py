"""Run an agent many times per task, check what really happened each time, and count every run."""

import asyncio
import contextlib
import copy
import inspect
import os
import signal
import sys
import threading
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Mapping
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import CoroutineType, FrameType
from typing import Any

from steadyagent.encoding import type_name
from steadyagent.loading import RunLoadError, load_run
from steadyagent.recorder import Recorder, Run, _warn
from steadyagent.results import (
    MAX_NAME,
    MAX_PLANNED,
    Result,
    RunResult,
    end_line,
    every_run,
    load_result,
    plan_in_words,
    plan_line,
    shown,
    start_line,
    stop_line,
)
from steadyagent.signals import is_from_signal_handler
from steadyagent.storage import RunFile


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Attempt:
    """One run of one task, as the agent and the check see it.

    `input` is a fresh copy, `state` is what `setup` returned and `run` is the Step 1 run. `output`
    is what the agent returned, and None until then. The printed form leaves out everything that
    could be private.
    """

    task_id: str
    number: int
    input: Any
    state: Any
    run: Run
    output: Any = None

    def __repr__(self) -> str:
        return f"Attempt(task_id={self.task_id!r}, number={self.number})"


def measure(
    agent: Callable[[Attempt], Any],
    *,
    setup: Callable[[], Any] | None,
    check: Callable[[Attempt], bool],
    tasks: Mapping[str, Any],
    runs: int,
    recorder: Recorder,
    all_of: int = 3,
    max_total_runs: int = 100,
    agent_version: str | None = None,
    random_sample: bool = False,
) -> Result:
    """Run `agent` `runs` times on each task, one run at a time, and count how often it succeeds.

    `tasks` maps task IDs to inputs. Before each run `setup` makes a fresh world, which the agent
    and the check see as `attempt.state`. Pass None only if repeating the agent does no harm. After
    the run `check` says whether the agent really succeeded, with exactly True or False. The agent
    may be `async`. `recorder` must be the one its tools belong to, and the agent must not open a
    run of its own: what it does and claims there is not counted here.

    An error in the agent is a failed run. An error in `setup` or `check`, or any other answer from
    `check`, stops the experiment, and the runs that are left count as undecided. The result is also
    in a file; see `load_result`.

    Raises TypeError, ValueError, RuntimeError or OSError before the first run if the plan makes no
    sense, a function cannot be used, an event loop or another `measure` is running, or the file
    cannot be written. On Ctrl-C no new run starts, the path of the file is written to standard
    error and KeyboardInterrupt is raised. In a thread other than the main one, as with
    `asyncio.to_thread`, Ctrl-C does not reach the experiment and it runs on.
    """
    __tracebackhide__ = True  # pytest would print the arguments, and so the inputs
    _check_function("agent", agent, may_be_async=True)
    _check_function("check", check)
    if setup is not None:
        _check_function("setup", setup)
    if not isinstance(recorder, Recorder):
        raise TypeError("recorder must be the Recorder that the agent's tools belong to")
    if not isinstance(tasks, Mapping):
        raise TypeError("tasks must map task IDs to inputs")
    inputs = dict(tasks)
    _check_counts(len(inputs), runs, all_of, max_total_runs)
    if type(random_sample) is not bool:
        raise TypeError("random_sample must be True or False")
    probe = recorder.run(None)  # never started; it only shows what Step 1 would hide
    for task_id in inputs:
        _check_text("a task ID", task_id, probe)
    if agent_version is not None:
        _check_text("agent_version", agent_version, probe)
    _check_no_loop()
    for task_id, given in inputs.items():
        inputs[task_id] = _copy_input(task_id, given)

    file = RunFile(recorder._folder, uuid.uuid4().hex, "experiments")
    plan = Result(file.path, tuple(inputs), runs, all_of, agent_version, random_sample)
    experiment = _Experiment(plan, agent, setup, check, inputs, recorder, file)
    # Everything that must be undone is done inside. It is undone twice, because a timeout of the
    # caller can raise in the middle of the first time.
    try:
        try:
            result = experiment.run()
        finally:
            experiment.release()
    finally:
        experiment.release()
    if experiment.interrupted:
        with contextlib.suppress(Exception):  # there may be no usable standard error
            sys.stderr.write(f"steadyagent: interrupted. Results so far: {shown(str(file.path))}\n")
        if experiment.ctrl_c_is_waiting:
            signal.raise_signal(signal.SIGINT)
        raise KeyboardInterrupt
    return result


# --- What is refused ---


def _check_function(name: str, function: object, *, may_be_async: bool = False) -> None:
    __tracebackhide__ = True

    def is_a(*kinds: Callable[[object], bool]) -> bool:
        return any(kind(c) for kind in kinds for c in (function, type(function).__call__))

    if not callable(function):
        raise TypeError(f"{name} must be a function")
    if is_a(inspect.isgeneratorfunction, inspect.isasyncgenfunction):
        raise TypeError(f"{name} is a generator function, so calling it would not run it")
    if not may_be_async and is_a(inspect.iscoroutinefunction):
        raise TypeError(f"{name} must not be async")


def _check_counts(tasks: int, runs: int, all_of: int, max_total_runs: int) -> None:
    __tracebackhide__ = True
    for name, value in (("runs", runs), ("all_of", all_of), ("max_total_runs", max_total_runs)):
        if type(value) is not int:
            raise TypeError(f"{name} must be a whole number")
    plan = f"{plan_in_words(tasks, runs)} runs"
    if tasks == 0:
        raise ValueError(f"{plan}: there are no tasks")
    if not 1 <= all_of <= runs:
        raise ValueError(f"{plan}: all_of={all_of} must be at least 1 and at most runs={runs}")
    if max_total_runs > MAX_PLANNED:
        raise ValueError(f"{plan}: max_total_runs must be at most {MAX_PLANNED}")
    if tasks * runs > max_total_runs:
        raise ValueError(f"{plan}: more than max_total_runs={max_total_runs}")


def _check_text(name: str, text: object, probe: Run) -> None:
    """Refuse an identifier that would not be stored or printed exactly as it is."""
    __tracebackhide__ = True
    if type(text) is not str:
        raise TypeError(f"{name} must be text, not {type_name(text)}")
    if not text or not text.isprintable():
        raise ValueError(f"{name} is empty or has control characters")
    if len(text) > MAX_NAME:
        raise ValueError(f"{name} has more than {MAX_NAME} characters")
    if probe._capture(text) != text:
        raise ValueError(f"{name} would be changed by hiding secrets or by the cleaning function")


def _check_no_loop() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(
        "measure cannot be called while an event loop is running, as in a notebook. "
        "Use `await asyncio.to_thread(measure, ...)`"
    )


def _copy_input(task_id: str, given: Any) -> Any:
    __tracebackhide__ = True
    try:
        return copy.deepcopy(given)
    except Exception as error:
        if is_from_signal_handler(error):
            raise
        kind = shown(type_name(error))
    raise TypeError(f"the input of task {task_id!r} cannot be copied ({kind})")


# --- The experiment ---


class _CannotCount(Exception):
    """Something was returned that says nothing about whether the agent succeeded."""


# The experiment under way in each process. A forked child is another process.
_under_way: dict[int, "_Experiment"] = {}


class _Experiment:
    def __init__(
        self,
        plan: Result,
        agent: Callable[[Attempt], Any],
        setup: Callable[[], Any] | None,
        check: Callable[[Attempt], bool],
        inputs: dict[str, Any],
        recorder: Recorder,
        file: RunFile,
    ) -> None:
        self.interrupted = False
        self.ctrl_c_is_waiting = False
        self._plan = plan
        self._agent = agent
        self._setup = setup
        self._check = check
        self._inputs = inputs
        self._recorder = recorder
        self._file = file
        self._file_complete = True
        self._planned = every_run(plan.task_ids, plan.runs_per_task, {})
        self._known: dict[tuple[str, int], RunResult] = {}
        self._stopped: str | None = None
        self._process = os.getpid()
        self._previous: Callable[[int, FrameType | None], Any] | None = None
        self._task: asyncio.Task[Any] | None = None
        self._is_async = any(map(inspect.iscoroutinefunction, (agent, type(agent).__call__)))

    def run(self) -> Result:
        __tracebackhide__ = True
        if _under_way.setdefault(self._process, self) is not self:
            raise RuntimeError("another measure is under way in this process")
        self._listen_for_ctrl_c()
        self._file.append(
            plan_line(self._plan, self._file.path.stem, datetime.now(UTC).isoformat())
        )
        if self._file.git_may_see_it:
            folder = self._file.path.parent
            _warn(f"{folder} already existed; tell git to ignore the experiments in it")
        try:
            for run in self._planned:
                self._leave_if_forked()
                if self.interrupted or self._stopped is not None:
                    break
                copy_context().run(self._one_run, run.task_id, run.number)
        except KeyboardInterrupt:  # pressed twice while our own code was working
            self.interrupted = True
        if self.interrupted:
            self._stopped = "interrupted"
        if self._stopped is not None:
            self._write(stop_line(self._stopped, ended=len(self._known)))
        result = replace(
            self._plan,
            runs=every_run(self._plan.task_ids, self._plan.runs_per_task, self._known),
            stopped=self._stopped,
            file_complete=self._file_complete,
        )
        # The agent, or anybody else, may have removed or changed the file.
        return replace(result, file_complete=self._file_complete and _is_in_file(result))

    def release(self) -> None:
        """Let the next experiment start and put the Ctrl-C handler back. Can be called twice."""
        self._leave_if_forked()
        if _under_way.get(self._process) is self:
            del _under_way[self._process]
        if self._previous is not None:
            signal.signal(signal.SIGINT, self._previous)
        with contextlib.suppress(OSError):
            self._file.close()

    def _write(self, line: bytes) -> bool:
        """Write a line. If that fails, no new run may start."""
        self._leave_if_forked()
        try:
            self._file.append(line)
            return True
        except OSError as error:
            if is_from_signal_handler(error):
                raise
            self._file_complete = False
            if self._stopped is None and len(self._known) < len(self._planned):
                self._stopped = f"the file could not be written ({type_name(error)})"
            return False

    def _one_run(self, task_id: str, number: int) -> None:
        run = self._recorder.run(task_id, task_id=task_id, agent_version=self._plan.agent_version)
        if self._write(start_line(task_id, number, run.id)):
            result = self._attempt(task_id, number, run)
            self._known[task_id, number] = result
            self._write(end_line(result))

    def _attempt(self, task_id: str, number: int, run: Run) -> RunResult:
        verdict, error_type, problem = "undecided", None, None
        step = "copying the input"
        run_id, path = run.id, run.path  # the agent could change them
        try:
            given = self._call(copy.deepcopy, self._inputs[task_id])
            step = "setup"
            state = None if self._setup is None else self._call(self._setup)
            if type(state) is CoroutineType:
                _close(state)
                raise _CannotCount("setup returned coroutine, which never ran")
            step = "the agent"
            attempt = Attempt(task_id, number, given, state, run)
            with run:
                if self._is_async:
                    output = self._run_async(attempt)
                else:
                    output = self._call(self._agent, attempt)
            if issubclass(type(output), Awaitable | Generator | AsyncGenerator):
                _close(output)
                raise _CannotCount(
                    f"the agent returned {type_name(output)}, so it never really ran"
                )
            step = "check"
            answer = self._call(self._check, replace(attempt, output=output))
            if answer is not True and answer is not False:
                _close(answer)
                kind = _full_type_name(answer)
                advice = ". Use bool(...)" if type_name(answer).startswith("bool") else ""
                raise _CannotCount(f"check returned {kind}, not True or False{advice}")
            verdict = "passed" if answer else "failed"
        except _CannotCount as error:
            problem = str(error)
        except BaseException as error:
            # `isinstance` would ask the error for its class, which can run code of the caller.
            self.interrupted |= issubclass(type(error), KeyboardInterrupt)
            error_type = type_name(error)[:MAX_NAME]
            if step == "the agent":
                verdict = "failed"
            else:
                problem = f"{step} raised {error_type}"
        if self.interrupted:
            verdict, error_type = "undecided", None
        elif problem is not None:
            self._stopped = f"{problem}, in run {number} of {task_id}"
        return RunResult(
            task_id,
            number,
            run_id,
            verdict,
            claim=run.claim if run.claim != "unknown" else None,
            error_type=error_type,
            record_complete=_is_complete(path) if step in ("the agent", "check") else None,
        )

    # --- The caller's code ---

    def _call(self, function: Callable[..., Any], *arguments: Any) -> Any:
        """Call code of the caller. The first Ctrl-C raises only in here and in an async agent."""
        self._leave_if_forked()
        if self.interrupted:
            raise KeyboardInterrupt
        try:
            result = function(*arguments)
        except BaseException as error:
            self._leave_if_forked(error)
            raise
        self._leave_if_forked()
        return result

    def _run_async(self, attempt: Attempt) -> Any:
        async def main() -> tuple[Any, BaseException | None]:
            self._task = asyncio.current_task()
            output, error = None, None
            try:
                if self.interrupted:
                    raise KeyboardInterrupt
                coroutine = self._agent(attempt)
                if self.interrupted:  # it has not started, and must not
                    _close(coroutine)
                    raise KeyboardInterrupt
                output = await coroutine
            except BaseException as raised:  # asyncio would log some of these with their message
                error = raised
            self._leave_if_forked(error)  # before the child can touch the parent's event loop
            return output, error

        try:
            with asyncio.Runner() as runner:
                try:
                    output, error = runner.run(main())
                except BaseException as raised:  # a background task or a callback raised it
                    self._leave_if_forked(raised)
                    raise
                self._leave_if_forked()
        except BaseException as raised:  # the same, while the loop was closed
            self._leave_if_forked(raised)
            raise
        self._leave_if_forked()
        if error is not None:
            raise error
        return output

    def _leave_if_forked(self, error: BaseException | None = None) -> None:
        """End a forked child that came back from the caller's code. It is not our experiment.

        A child can come back in many ways, so this is also called wherever a run starts, the file
        is written or `measure` ends.
        """
        if os.getpid() != self._process:
            code: object = None if error is None else 1
            if issubclass(type(error), SystemExit):
                code = getattr(error, "code", 1)
            os._exit(code & 0xFF if isinstance(code, int) else int(code is not None))

    # --- Ctrl-C ---

    def _listen_for_ctrl_c(self) -> None:
        """Handle Ctrl-C, if this is the main thread and Python code would handle it now.

        Otherwise there is nobody to pass it on to, and a handler from outside Python could not be
        put back.
        """
        if threading.current_thread() is threading.main_thread():
            previous = signal.getsignal(signal.SIGINT)
            if callable(previous):
                self._previous = previous
                signal.signal(signal.SIGINT, self._on_ctrl_c)

    def _on_ctrl_c(self, number: int, frame: FrameType | None) -> None:
        """Note that no new run may start, and pass Ctrl-C on.

        If our own code or asyncio's is working, the first one is passed on when that is done. A
        second one never waits, so nobody is stuck.
        """
        first, self.interrupted = not self.interrupted, True
        task = self._task
        if task is not None and not task.done():
            if first and self._previous is signal.default_int_handler:
                # What asyncio.run does with the first Ctrl-C. It leaves that to us, since our
                # handler was there before.
                task.cancel()
                task.get_loop().call_soon_threadsafe(lambda: None)  # wake the loop up
                return
        elif first and not _is_in_callers_code(frame):
            self.ctrl_c_is_waiting = True
            return
        if self._previous is not None:
            self._previous(number, frame)


def _is_in_callers_code(frame: FrameType | None) -> bool:
    while frame is not None:
        if frame.f_code is _Experiment._call.__code__:
            return True
        frame = frame.f_back
    return False


def _close(value: object) -> None:
    """Close a coroutine that never started, or Python warns about it later."""
    if type(value) is CoroutineType and inspect.getcoroutinestate(value) == inspect.CORO_CREATED:
        value.close()


def _full_type_name(value: object) -> str:
    """The name of a type with its module, so that `numpy.bool` does not look like `bool`."""
    module = str(type.__dict__["__module__"].__get__(type(value)))
    name = type_name(value)
    return (name if module == "builtins" else f"{module}.{name}")[:MAX_NAME]


def _is_complete(path: Path) -> bool:
    try:
        return load_run(path).complete
    except (RunLoadError, MemoryError):
        return False


def _is_in_file(result: Result) -> bool:
    try:
        return load_result(result.path) == result
    except (RunLoadError, MemoryError):
        return False
