"""Record what an agent does, without ever changing what it does.

Nothing here lets an error of its own reach the agent. Errors raised by the agent's code always do,
also when they come from a signal handler that interrupts the recorder, such as a timeout.
"""

import functools
import inspect
import os
import sys
import threading
import time
import uuid
import warnings
from collections.abc import Callable
from contextvars import ContextVar, copy_context
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, NamedTuple, ParamSpec, Self, TypeVar, cast, overload

from steadyagent.encoding import Marker, copy_value, pack, to_json, type_name
from steadyagent.loading import NOT_RECORDED, SCHEMA_VERSION
from steadyagent.redaction import Secrets
from steadyagent.signals import is_from_signal_handler
from steadyagent.storage import RunFile

P = ParamSpec("P")
R = TypeVar("R")

_OUTCOMES = ("success", "failure", "unknown")


class SteadyagentWarning(UserWarning):
    """The recorder lost something, or was used in a way that records nothing."""


def _warn(message: str) -> bool:
    """Warn without raising. If warnings are errors, write to standard error instead.

    Returns False if the user could not be told in either way.
    """
    try:
        warnings.warn(f"steadyagent: {message}", SteadyagentWarning, stacklevel=2)
    except Exception as error:
        if is_from_signal_handler(error):
            raise
        try:
            sys.stderr.write(f"SteadyagentWarning: {message}\n")
        except Exception as second:
            if is_from_signal_handler(second):
                raise
            return False
    return True


class _Scope(NamedTuple):
    """Where in which run the current code is, and the scope around it."""

    run: "Run"
    call_id: str | None
    outer: "_Scope | None"


_current: ContextVar[_Scope | None] = ContextVar("steadyagent_scope", default=None)
# When the cleaning function that is running began, or -1. It is only ever set in a copy of the
# context, so nothing can leave it set in the agent's.
_cleaning_since: ContextVar[int] = ContextVar("steadyagent_cleaning_since", default=-1)


def _enter(scope: _Scope, before: _Scope | None) -> None:
    """Set the current scope. If a signal handler raises at that moment, set it back."""
    try:
        _current.set(scope)
    except BaseException:
        _current.set(before)
        raise


def _cleaned(clean: Callable[[Any], Any], tree: Any) -> Any:
    """Clean a value. Call this in a copy of the context."""
    _cleaning_since.set(time.perf_counter_ns())
    return copy_value(clean(tree))


class Recorder:
    """Records runs to JSON Lines files under `folder`.

    `clean`, if given, is called once with a copy of every captured value before it is written and
    returns what to store instead. If it raises, a marker is stored and never the original value.
    It does not see token counts, IDs, outcomes or times. Tools and model calls that it uses itself
    are not recorded.

    A folder that cannot be used does not raise, here or later. The agent runs as normal, the
    recorder warns once per run, and the run loads as incomplete or has no file.
    """

    def __init__(
        self,
        folder: str | os.PathLike[str] = ".steadyagent",
        *,
        clean: Callable[[Any], Any] | None = None,
    ) -> None:
        try:
            self._folder = Path(folder)
            self._folder = self._folder.absolute()
        except Exception as error:
            if is_from_signal_handler(error):
                raise
            _warn(f"the folder cannot be used ({type(error).__name__})")
            self._folder = getattr(self, "_folder", Path(os.devnull))
        self._clean = clean
        self._warned_about_git = False

    def _warn_about_git(self, folder: Path) -> None:
        if not self._warned_about_git:
            self._warned_about_git = True
            _warn(f"{folder} already existed; tell git to ignore the recordings in it")

    def run(
        self,
        task: Any,
        *,
        task_id: str | None = None,
        agent_version: str | None = None,
        input: Any = NOT_RECORDED,
        metadata: Any = NOT_RECORDED,
    ) -> "Run":
        """Describe one run of the agent. Use the result once, in a `with` block.

        Give repeats of the same task the same `task_id`. Fields left out are stored as absent.
        `task_id` and `agent_version` must be text. If one is not, or if hiding secrets or your
        cleaning function would change it, this warns and stores it as absent, because two
        different IDs could otherwise end up equal.
        If recording fails, the block still runs normally and a warning is given once.
        """
        return Run(
            self,
            self._folder,
            self._clean,
            {
                "steadyagent.task": task,
                "steadyagent.input": input,
                "steadyagent.metadata": metadata,
            },
            {"steadyagent.task_id": task_id, "steadyagent.agent_version": agent_version},
        )

    @overload
    def tool(self, function: Callable[P, R], /) -> Callable[P, R]: ...

    @overload
    def tool(
        self, /, *, record_arguments: bool = True, record_result: bool = True
    ) -> Callable[[Callable[P, R]], Callable[P, R]]: ...

    def tool(
        self,
        function: Callable[P, R] | None = None,
        /,
        *,
        record_arguments: bool = True,
        record_result: bool = True,
    ) -> Callable[P, R] | Callable[[Callable[P, R]], Callable[P, R]]:
        """Record every call of a normal or `async` function.

        The function's result and exceptions reach the caller unchanged, also when recording fails.
        Only the type of an exception is stored. Outside a run the function works, is not recorded,
        and warns once. Raises TypeError when decorating a generator function or a `staticmethod` or
        `classmethod` object.
        """

        def decorate(target: Callable[P, R]) -> Callable[P, R]:
            return _wrap_tool(_Tool(self, target, record_arguments, record_result))

        return decorate if function is None else decorate(function)


class Run:
    """One run. Create it with `Recorder.run`. `path` is its file and `id` its random ID."""

    def __init__(
        self,
        recorder: Recorder,
        folder: Path,
        clean: Callable[[Any], Any] | None,
        start: dict[str, Any],
        identifiers: dict[str, Any],
    ) -> None:
        self.id = uuid.uuid4().hex
        self._file = RunFile(folder, self.id)
        self.path = self._file.path
        self._recorder = recorder
        self._clean = clean
        self._start = start
        self._identifiers = identifiers
        self._secrets = Secrets()
        # Re-entrant, so a signal handler that calls a tool cannot block the thread it interrupts.
        self._lock = threading.RLock()
        self._process = os.getpid()
        self._forked = False
        self._sequence = 0
        self._lost_events = False
        self._open_calls = 0
        self._state = "new"
        self._extra_blocks = 0
        self._warned = False
        self._outcome = {
            "steadyagent.outcome": "unknown",
            "steadyagent.outcome_source": "no_finish",
        }
        self._output: Any = NOT_RECORDED
        self._outer: _Scope | None = None
        self._started_ns = 0

    def __enter__(self) -> Self:
        if self._state != "new":
            _warn("a run can be used only once; this extra block changes nothing")
            self._extra_blocks += 1
            return self
        self._state = "open"
        self._outer = _current.get()
        try:
            self._started_ns = time.perf_counter_ns()
            values = {name: self._capture(value) for name, value in self._start.items()}
            self._write("run_start", self._checked_identifiers(), values)
            if self._file.git_may_see_it:
                self._recorder._warn_about_git(self.path.parent)
        except Exception as error:
            self._lost(error)
            if is_from_signal_handler(error):
                raise
        _enter(_Scope(self, None, self._outer), self._outer)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._extra_blocks:
            self._extra_blocks -= 1
            return
        _current.set(self._outer)
        facts: dict[str, Any] = dict(self._outcome)
        if error is not None:
            facts = {"steadyagent.outcome": "failure", "steadyagent.outcome_source": "exception"}
            facts["error.type"] = type_name(error)
        self._state = "ended"
        if self._process != os.getpid() or self._forked:
            return  # only the process that started the run may say how it ended
        try:
            facts["steadyagent.duration_ns"] = time.perf_counter_ns() - self._started_ns
            self._write("run_end", facts, {"steadyagent.output": self._output})
        except Exception as failure:
            self._lost(failure)
            if is_from_signal_handler(failure):
                raise

    @property
    def claim(self) -> str | None:
        """The outcome last given to `finish`, or None if it was not called."""
        reported = self._outcome["steadyagent.outcome_source"] == "reported"
        return self._outcome["steadyagent.outcome"] if reported else None

    def _checked_identifiers(self) -> dict[str, str]:
        """Keep the identifiers that can be stored exactly as they were given."""
        kept = {}
        for name, value in self._identifiers.items():
            if value is None:
                continue
            short = name.removeprefix("steadyagent.")
            if type(value) is not str:
                _warn(f"{short} is not text; stored as absent")
            elif self._secrets.hide_remembered(self._capture(value)) != value:
                _warn(f"{short} would be changed by hiding or cleaning; stored as absent")
            else:
                kept[name] = value
        return kept

    def finish(self, outcome: str, output: Any = NOT_RECORDED) -> None:
        """Report how the run went: `success`, `failure` or `unknown`. The last report counts.

        This is stored as a claim by your code, not as proof. Any other word warns and is stored as
        `unknown`. An exception that leaves the block afterwards still makes the run a failure.
        """
        if self._is_being_cleaned():
            return
        if self._state != "open":
            _warn("finish() was called outside the run's block and is not recorded")
            return
        if not (type(outcome) is str and outcome in _OUTCOMES):
            shown = repr(outcome) if type(outcome) is str else type_name(outcome)
            _warn(f"outcome {shown} is not one of {', '.join(_OUTCOMES)}; stored as unknown")
            outcome = "unknown"
        self._output = self._capture(output)
        self._outcome = {
            "steadyagent.outcome": outcome,
            "steadyagent.outcome_source": "reported",
        }

    def model_call(self, model: Any, *, input: Any = NOT_RECORDED) -> "ModelCallBlock":
        """Record one model call. Use the result in a `with` block around the real call.

        An exception inside the block is recorded by type and raised again. If recording fails, the
        block still runs normally.
        """
        return ModelCallBlock(self, model, input)

    def wrap(self, function: Callable[P, R]) -> Callable[P, R]:
        """Return a version of `function` that belongs to this run in whatever thread it runs.

        Thread pools do not carry the current run by themselves; `asyncio.to_thread` does. Results
        and exceptions are unchanged. Calls made after the run has ended are not recorded.
        """
        here = _current.get()
        scope = here if here is not None and here.run is self else _Scope(self, None, None)

        if inspect.iscoroutinefunction(function):

            async def run_async(*args: P.args, **kwargs: P.kwargs) -> Any:
                before = _current.get()
                _current.set(scope)
                try:
                    return await function(*args, **kwargs)
                finally:
                    _current.set(before)

            return cast(Callable[P, R], functools.wraps(function)(run_async))

        @functools.wraps(function)
        def run_here(*args: P.args, **kwargs: P.kwargs) -> R:
            before = _current.get()
            _current.set(scope)
            try:
                return function(*args, **kwargs)
            finally:
                _current.set(before)

        return run_here

    def _is_being_cleaned(self) -> bool:
        """Whether this is called by a cleaning function that began after the run did.

        What such a function calls is not recorded, or it could call itself. A run that starts later
        is always recorded, also in a background task that a cleaning function left behind.
        """
        return self._started_ns <= _cleaning_since.get()

    def _capture(self, value: Any, names: frozenset[str] = frozenset()) -> Any:
        """Copy a value, hide its secrets and clean it. Returns a marker if that fails."""
        if value is NOT_RECORDED:
            return value
        failure, kind = "a value could not be captured", "not_captured"
        try:
            tree = self._secrets.hide_named(copy_value(value))
            if self._clean is None:
                return tree
            tree = self._secrets.hide_remembered(tree, names)
            failure, kind = "the cleaning function failed", "cleaning_failed"
            if _cleaning_since.get() >= 0:
                return Marker(kind, type_name(value))
            return self._secrets.hide_named(copy_context().run(_cleaned, self._clean, tree))
        except Exception as error:
            if is_from_signal_handler(error):
                self._lost_events = True
                raise
            self._warn_once(f"{failure} ({type(error).__name__})")
            return Marker(kind, type_name(value))
        except BaseException:  # such as KeyboardInterrupt
            self._lost_events = True
            raise

    def _exclusive(self) -> threading.RLock:
        """The lock for this process. A fork may copy it locked, by a thread that is not copied."""
        if self._process != os.getpid():
            self._process = os.getpid()
            self._forked = True
            self._lock = threading.RLock()
        return self._lock

    def _write(
        self,
        event: str,
        facts: dict[str, Any],
        values: dict[str, Any],
        names: frozenset[str] = frozenset(),
    ) -> None:
        """Write one event.

        `facts` come from the recorder or were checked by it, and are written as they are. `values`
        are the user's and must already be captured. `names` are the tool's parameter names.
        A failure here uses up the event's number, which leaves a visible gap. If this raises, or
        could not be called, the caller must use `_lost` so that the gap appears all the same.
        """
        failure: Exception | None = None
        with self._exclusive():
            sequence = self._sequence + self._lost_events
            self._lost_events = False
            self._sequence = sequence + 1
            try:
                line: dict[str, Any] = {
                    "steadyagent.schema_version": SCHEMA_VERSION,
                    "steadyagent.run.id": self.id,
                    "steadyagent.sequence": sequence,
                    "steadyagent.time": datetime.now(UTC).isoformat(),
                    "steadyagent.event": event,
                }
                for name, fact in facts.items():
                    line[name] = to_json(fact)
                for name, value in values.items():
                    if value is not NOT_RECORDED:
                        # Under the lock, so a secret caught by any earlier event is known here.
                        line[name] = to_json(self._secrets.hide_remembered(value, names))
                self._file.append(pack(line))
            except Exception as error:
                failure = error
            if self._state == "ended" and self._open_calls == 0:
                self._file.close()
        if failure is not None:
            if is_from_signal_handler(failure):
                raise failure
            self._warn_lost(failure)

    def _lost(self, error: Exception) -> None:
        """Note that an event was lost before it got a number. Raises only for a signal."""
        self._lost_events = True
        try:
            self._warn_lost(error)
        except Exception as second:
            if type(second) is not RecursionError and is_from_signal_handler(second):
                raise

    def _warn_lost(self, error: Exception) -> None:
        self._warn_once(f"an event was not recorded ({type(error).__name__})")

    def _warn_once(self, message: str) -> None:
        if not self._warned:
            self._warned = True
            self._warned = _warn(f"{message}; the agent is not affected. Run {self.id}")


class _Call:
    """A model or tool call between its start and its end. Its methods may raise."""

    def __init__(self, run: Run, kind: str, id_field: str, facts: dict[str, Any]) -> None:
        self.run = run
        self._kind = kind
        self.before = _current.get()
        inside = self.before if self.before is not None and self.before.run is run else None
        self.id = uuid.uuid4().hex[:16]
        self._facts = {id_field: self.id, **facts}
        if inside is not None and inside.call_id is not None:
            self._facts["steadyagent.parent_call_id"] = inside.call_id
        self._outer = inside.outer if inside is not None else self.before
        self._started_ns = 0

    def start(self, values: dict[str, Any], names: frozenset[str] = frozenset()) -> None:
        """Write the start event. `values` must already be captured."""
        run = self.run
        with run._exclusive():
            run._open_calls += 1
        run._write(f"{self._kind}_start", self._facts, values, names)
        scope = _Scope(run, self.id, self._outer)
        self._started_ns = time.perf_counter_ns()
        _enter(scope, self.before)

    def end(
        self, error: BaseException | None, facts: dict[str, Any], values: dict[str, Any]
    ) -> None:
        """Write the end event. `values` must already be captured."""
        run = self.run
        duration = time.perf_counter_ns() - self._started_ns
        facts = {**self._facts, **facts, "steadyagent.duration_ns": duration}
        if error is not None:
            facts["error.type"] = type_name(error)
        with run._exclusive():
            run._open_calls -= 1
        run._write(f"{self._kind}_end", facts, values)


class ModelCallBlock:
    """A model call being recorded. Create it with `Run.model_call`."""

    def __init__(self, run: Run, model: Any, input: Any) -> None:
        self._run = run
        self._start = {"gen_ai.request.model": model, "steadyagent.model_call.input": input}
        self._end: dict[str, Any] = {}
        self._counts: dict[str, int] = {}
        self._call: _Call | None = None
        self._inside = False

    def __enter__(self) -> Self:
        self._inside = True
        self._end, self._counts = {}, {}
        if self._run._is_being_cleaned():
            return self
        if self._run._state != "open":
            _warn("a model call outside the run's block is not recorded")
            return self
        try:
            call = _Call(self._run, "model", "steadyagent.model_call.id", {})
            call.start({name: self._run._capture(value) for name, value in self._start.items()})
            self._call = call
        except Exception as error:
            self._run._lost(error)
            if is_from_signal_handler(error):
                raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        call, self._call = self._call, None
        self._inside = False
        if call is not None:
            _current.set(call.before)
            try:
                call.end(error, self._counts, self._end)
            except Exception as failure:
                self._run._lost(failure)
                if is_from_signal_handler(failure):
                    raise

    def finish(
        self,
        *,
        output: Any = NOT_RECORDED,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        response_model: Any = NOT_RECORDED,
    ) -> None:
        """Store what the model returned. Leave out or pass None for a count you do not have.

        `input_tokens` must include cached tokens; this warns if there are more cached tokens than
        that. A count that is not a whole number of zero or more warns and is stored as absent.
        Outside the block this warns and stores nothing.
        """
        if not self._inside:
            _warn("finish() was called outside the model call's block and is not recorded")
            return
        if self._run._is_being_cleaned():
            return
        self._end = {
            "steadyagent.model_call.output": self._run._capture(output),
            "gen_ai.response.model": self._run._capture(response_model),
        }
        counts: dict[str, int] = {}
        for name, field, count in (
            ("input_tokens", "gen_ai.usage.input_tokens", input_tokens),
            ("output_tokens", "gen_ai.usage.output_tokens", output_tokens),
            ("cache_read_tokens", "gen_ai.usage.cache_read.input_tokens", cache_read_tokens),
            ("cache_write_tokens", "gen_ai.usage.cache_write.input_tokens", cache_write_tokens),
        ):
            if type(count) is int and count >= 0:
                counts[field] = count
            elif count is not None:
                _warn(f"{name} is not a whole number of zero or more; stored as absent")
        total = counts.get("gen_ai.usage.input_tokens")
        cached = sum(count for field, count in counts.items() if ".cache_" in field)
        if total is not None and cached > total:
            _warn(
                f"{cached} cached tokens are more than the {total} input_tokens that include them"
            )
        self._counts = counts


class _Tool:
    """A decorated function and how to record it."""

    def __init__(
        self, recorder: Recorder, function: Callable[..., Any], arguments: bool, result: bool
    ) -> None:
        if isinstance(function, staticmethod | classmethod):
            raise TypeError("put @recorder.tool under @staticmethod or @classmethod, not above it")
        call = type(function).__call__
        if any(
            check(candidate)
            for check in (inspect.isgeneratorfunction, inspect.isasyncgenfunction)
            for candidate in (function, call)
        ):
            raise TypeError("a generator function cannot be recorded as a tool")
        self.is_async = inspect.iscoroutinefunction(function) or inspect.iscoroutinefunction(call)
        self.function = function
        self.name = str(getattr(function, "__name__", type_name(function)))
        self._recorder = recorder
        self._record_arguments = arguments
        self._record_result = result
        self._warned = False
        self._positional: list[str] = []
        self._named: set[str] = set()
        self._names: frozenset[str] = frozenset()
        self._extra_positional, self._extra_named = "*", "**"
        self._read_signature()

    def _read_signature(self) -> None:
        try:
            parameters = inspect.signature(self.function).parameters.values()
        except Exception as error:  # some built-in functions have none
            if is_from_signal_handler(error):
                raise
            return
        for parameter in parameters:
            if parameter.kind is parameter.VAR_POSITIONAL:
                self._extra_positional = parameter.name
            elif parameter.kind is parameter.VAR_KEYWORD:
                self._extra_named = parameter.name
            else:
                if parameter.kind is not parameter.KEYWORD_ONLY:
                    self._positional.append(parameter.name)
                if parameter.kind is not parameter.POSITIONAL_ONLY:
                    self._named.add(parameter.name)
        self._names = frozenset(parameter.name for parameter in parameters)

    def _name_arguments(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        """Name the arguments as passed. Unlike `Signature.bind`, this accepts wrong calls."""
        named = dict(zip(self._positional, args, strict=False))
        extra_named: dict[str, Any] = {}
        for name, value in kwargs.items():
            (named if name in self._named and name not in named else extra_named)[name] = value
        if len(args) > len(self._positional):
            named[self._extra_positional] = list(args[len(self._positional) :])
        if extra_named:
            named[self._extra_named] = extra_named
        return named

    def start(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> _Call | None:
        """Record the start of a call. Raises only what a signal handler raised."""
        run: Run | None = None
        try:
            scope = _current.get()
            while scope is not None and scope.run._recorder is not self._recorder:
                scope = scope.outer
            if scope is None or scope.run._state != "open":
                if _cleaning_since.get() < 0:
                    self._warn_outside()
                return None
            if scope.run._is_being_cleaned():
                return None
            run = scope.run
            values = {}
            if self._record_arguments:
                arguments = self._name_arguments(args, kwargs)
                values["gen_ai.tool.call.arguments"] = run._capture(arguments, self._names)
            call = _Call(run, "tool", "gen_ai.tool.call.id", {"gen_ai.tool.name": self.name})
            call.start(values, self._names)
            return call
        except Exception as error:
            if run is not None:
                run._lost_events = True
            try:
                raise_it = self._must_reach_agent(run, error)
            except RecursionError:  # even one more call can be too much near the limit
                return None
            if raise_it:
                raise
            return None
        except BaseException:  # such as KeyboardInterrupt
            if run is not None:
                run._lost_events = True
            raise

    def end(self, call: _Call, error: BaseException | None, result: Any) -> None:
        """Record the end of a call. Raises only what a signal handler raised."""
        _current.set(call.before)
        try:
            values = {}
            if error is None and self._record_result:
                values["gen_ai.tool.call.result"] = call.run._capture(result)
            call.end(error, {}, values)
        except Exception as failure:
            call.run._lost_events = True
            try:
                raise_it = self._must_reach_agent(call.run, failure)
            except RecursionError:
                return
            if raise_it:
                raise

    @staticmethod
    def _must_reach_agent(run: Run | None, error: Exception) -> bool:
        if run is not None:
            run._lost(error)
        return is_from_signal_handler(error)

    def _warn_outside(self) -> None:
        if not self._warned:
            self._warned = True
            _warn(f"tool {self.name!r} was called outside a run and is not recorded")


def _wrap_tool(tool: _Tool) -> Callable[..., Any]:
    function = tool.function
    if tool.is_async:

        async def record_async(*args: Any, **kwargs: Any) -> Any:
            call = tool.start(args, kwargs)
            if call is None:
                return await function(*args, **kwargs)
            try:
                result = await function(*args, **kwargs)
            except BaseException as error:
                tool.end(call, error, None)
                raise
            tool.end(call, None, result)
            return result

        return functools.wraps(function)(record_async)

    def record(*args: Any, **kwargs: Any) -> Any:
        call = tool.start(args, kwargs)
        if call is None:
            return function(*args, **kwargs)
        try:
            result = function(*args, **kwargs)
        except BaseException as error:
            tool.end(call, error, None)
            raise
        tool.end(call, None, result)
        return result

    return functools.wraps(function)(record)
