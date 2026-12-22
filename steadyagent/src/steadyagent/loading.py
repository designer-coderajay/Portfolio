"""Read a run file back, and say what is missing from it."""

import enum
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from steadyagent.encoding import CHECKSUM_START, Decoder, MarkerPlace, unpack

SCHEMA_VERSION = "1.0"


class NotRecorded(enum.Enum):
    """The type of `NOT_RECORDED`. It is falsy, and it is not equal to None or zero."""

    NOT_RECORDED = "not recorded"

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "NOT_RECORDED"


NOT_RECORDED: Final = NotRecorded.NOT_RECORDED

# What the recorder writes in the fields that are its own. Anything else in them is damage. Fields
# that hold the user's values may contain any value, and unknown fields are kept as they are.
_TEXT_FIELDS = (
    "steadyagent.schema_version",
    "steadyagent.run.id",
    "steadyagent.time",
    "steadyagent.event",
    "steadyagent.task_id",
    "steadyagent.agent_version",
    "steadyagent.outcome",
    "steadyagent.outcome_source",
    "steadyagent.model_call.id",
    "steadyagent.parent_call_id",
    "gen_ai.tool.call.id",
    "gen_ai.tool.name",
    "error.type",
)
_COUNT_FIELDS = (
    "steadyagent.sequence",
    "steadyagent.duration_ns",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens",
)
_ALWAYS = (
    "steadyagent.schema_version",
    "steadyagent.run.id",
    "steadyagent.sequence",
    "steadyagent.time",
    "steadyagent.event",
)
_REQUIRED = {
    "model_start": ("steadyagent.model_call.id",),
    "model_end": ("steadyagent.model_call.id",),
    "tool_start": ("gen_ai.tool.call.id", "gen_ai.tool.name"),
    "tool_end": ("gen_ai.tool.call.id", "gen_ai.tool.name"),
    "run_end": ("steadyagent.outcome",),
}


def _check_fields(event: dict[str, Any]) -> None:
    """Raise ValueError if a field the recorder controls is absent or holds the wrong type."""
    for name in _TEXT_FIELDS:
        if name in event and type(event[name]) is not str:
            raise ValueError(name)
    for name in _COUNT_FIELDS:
        if name in event and (type(event[name]) is not int or event[name] < 0):
            raise ValueError(name)
    for name in (*_ALWAYS, *_REQUIRED.get(event["steadyagent.event"], ())):
        if name not in event:
            raise ValueError(name)


class RunLoadError(Exception):
    """A file could not be loaded: unreadable, not a recording, or from an unknown version."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One tool call. `finished` is False when the file has no end for it."""

    id: str
    parent_id: str | None
    name: str
    finished: bool
    arguments: Any
    result: Any
    error_type: str | None
    duration_ns: int | None


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One model call. `finished` is False when the file has no end for it.

    `input_tokens` includes cached tokens. A count nobody reported is `NOT_RECORDED`, never zero.
    """

    id: str
    parent_id: str | None
    model: Any
    finished: bool
    input: Any
    output: Any
    response_model: Any
    input_tokens: int | Literal[NotRecorded.NOT_RECORDED]
    output_tokens: int | Literal[NotRecorded.NOT_RECORDED]
    cache_read_tokens: int | Literal[NotRecorded.NOT_RECORDED]
    cache_write_tokens: int | Literal[NotRecorded.NOT_RECORDED]
    error_type: str | None
    duration_ns: int | None

    @property
    def name(self) -> str:
        """The model asked for, as text."""
        return str(self.model)


@dataclass(frozen=True, slots=True)
class RunRecord:
    """A loaded run.

    `complete` is False when anything is known to be missing, and `reasons` says what. `outcome` is
    `success`, `failure`, `unknown`, or `interrupted` when the file has no end. `outcome_source` is
    `reported`, `exception` or `no_finish`. A reported success is a claim by the agent's code, not
    proof. Values that were never given are `NOT_RECORDED`. `events` holds every readable event,
    including fields and event types this version does not know.
    """

    run_id: str
    path: Path
    complete: bool
    reasons: tuple[str, ...]
    task: Any
    task_id: str | Literal[NotRecorded.NOT_RECORDED]
    agent_version: str | Literal[NotRecorded.NOT_RECORDED]
    input: Any
    output: Any
    metadata: Any
    outcome: str
    outcome_source: str | Literal[NotRecorded.NOT_RECORDED]
    error_type: str | None
    started_at: str | None
    duration_ns: int | None
    tool_calls: tuple[ToolCall, ...]
    model_calls: tuple[ModelCall, ...]
    markers: tuple[MarkerPlace, ...]
    redactions: tuple[MarkerPlace, ...]
    events: tuple[dict[str, Any], ...]

    @property
    def unfinished_calls(self) -> tuple[ToolCall | ModelCall, ...]:
        """Calls that started and have no end: what was under way if the process was killed."""
        calls: list[ToolCall | ModelCall] = [*self.model_calls, *self.tool_calls]
        return tuple(call for call in calls if not call.finished)


def load_run(path: str | os.PathLike[str]) -> RunRecord:
    """Load a recorded run.

    Missing, damaged or repeated events do not raise: the run loads with `complete` False and the
    `reasons` listed. Raises `RunLoadError` if the file cannot be opened, holds no readable event of
    a recording, or was written by an unknown major version. A file that was cut off before its
    first event was fully written loads as `interrupted`.
    """
    file = Path(path)
    try:
        lines = file.read_bytes().split(b"\n")
    except (OSError, ValueError) as error:  # ValueError: a path with a null byte
        raise RunLoadError(f"cannot read {file}: {error}") from error
    reader = _Reader(file.stem)
    for number, line in enumerate(lines, start=1):
        if line:
            reader.read(number, line, ended=number < len(lines))
    first = lines[0][: len(CHECKSUM_START)]
    if not reader.events and not (len(lines) == 1 and CHECKSUM_START.startswith(first)):
        raise RunLoadError(f"{file} has no readable event of a steadyagent recording")
    return reader.finish(file)


class _Reader:
    def __init__(self, run_id: str) -> None:
        self.events: list[dict[str, Any]] = []
        self._run_id = run_id
        self._reasons: list[str] = []
        self._places: list[MarkerPlace] = []

    def read(self, number: int, line: bytes, *, ended: bool) -> None:
        try:
            if not ended:
                raise ValueError("the line was cut off")
            raw = unpack(line)
            _check_fields(raw)
            decoder = Decoder(raw["steadyagent.sequence"])
            event = {key: decoder.from_json(value, (key,)) for key, value in raw.items()}
        except (ValueError, KeyError, TypeError, RecursionError):
            self._reasons.append(f"line {number} is damaged")
            return
        version, run_id = event["steadyagent.schema_version"], event["steadyagent.run.id"]
        if version.split(".")[0] != SCHEMA_VERSION.split(".")[0]:
            raise RunLoadError(f"schema version {version} is not supported by this version")
        if not self.events:
            self._run_id = run_id
        if run_id != self._run_id:
            self._reasons.append(f"line {number} belongs to another run")
            return
        self.events.append(event)
        self._places.extend(decoder.places)

    def finish(self, path: Path) -> RunRecord:
        self._check_sequence()
        starts = self._events_of("run_start")
        if len(starts) > 1:
            self._reasons.append("the run starts more than once")
        start = starts[0] if starts else {}
        tool_calls = tuple(_tool_call(*pair) for pair in self._pairs("tool", "gen_ai.tool.call.id"))
        model_calls = tuple(
            _model_call(*pair) for pair in self._pairs("model", "steadyagent.model_call.id")
        )
        for kind, calls in (("tool", tool_calls), ("model", model_calls)):
            for call in calls:
                if not call.finished:
                    self._reasons.append(f"{kind} call {call.name!r} ({call.id}) has no end")
        end = self._end()
        return RunRecord(
            run_id=self._run_id,
            path=path,
            complete=not self._reasons,
            reasons=tuple(self._reasons),
            task=start.get("steadyagent.task", NOT_RECORDED),
            task_id=start.get("steadyagent.task_id", NOT_RECORDED),
            agent_version=start.get("steadyagent.agent_version", NOT_RECORDED),
            input=start.get("steadyagent.input", NOT_RECORDED),
            metadata=start.get("steadyagent.metadata", NOT_RECORDED),
            output=end.get("steadyagent.output", NOT_RECORDED),
            outcome=end["steadyagent.outcome"],
            outcome_source=end.get("steadyagent.outcome_source", NOT_RECORDED),
            error_type=end.get("error.type"),
            started_at=start.get("steadyagent.time"),
            duration_ns=end.get("steadyagent.duration_ns"),
            tool_calls=tool_calls,
            model_calls=model_calls,
            markers=tuple(p for p in self._places if p.marker.kind != "redacted"),
            redactions=tuple(p for p in self._places if p.marker.kind == "redacted"),
            events=tuple(self.events),
        )

    def _events_of(self, name: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event["steadyagent.event"] == name]

    def _check_sequence(self) -> None:
        numbers = [event["steadyagent.sequence"] for event in self.events]
        if numbers != sorted(numbers):
            self._reasons.append("events are out of order")
        for number, count in Counter(numbers).items():
            if count > 1:
                self._reasons.append(f"event {number} is there more than once")
        present = set(numbers)
        expected = 0
        for number in sorted(present):
            if number > expected:
                self._reasons.append(f"{number - expected} missing before event {number}")
            expected = number + 1

    def _end(self) -> dict[str, Any]:
        ends = self._events_of("run_end")
        if not ends:
            self._reasons.append("the run has no end")
            return {"steadyagent.outcome": "interrupted"}
        if len(ends) > 1:
            self._reasons.append("the run ends more than once")
        if len({end["steadyagent.outcome"] for end in ends}) > 1:
            return {"steadyagent.outcome": "unknown"}
        return ends[0]

    def _pairs(self, kind: str, id_field: str) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
        """Pair the start and end of each call by its ID, in the order they were started."""
        starts, ends = (
            {event[id_field]: event for event in self._events_of(f"{kind}_{edge}")}
            for edge in ("start", "end")
        )
        for edge in ("start", "end"):
            counts = Counter(event[id_field] for event in self._events_of(f"{kind}_{edge}"))
            for identifier, count in counts.items():
                if count > 1:
                    self._reasons.append(f"{kind} call {identifier} has its {edge} more than once")
        for identifier in ends.keys() - starts.keys():
            self._reasons.append(f"{kind} call {identifier} has no start")
        ordered = dict.fromkeys([*starts, *ends])
        return [(i, starts.get(i, {}), ends.get(i, {})) for i in ordered]


def _tool_call(identifier: str, start: dict[str, Any], end: dict[str, Any]) -> ToolCall:
    return ToolCall(
        id=identifier,
        parent_id=(start or end).get("steadyagent.parent_call_id"),
        name=(start or end)["gen_ai.tool.name"],
        finished=bool(end),
        arguments=start.get("gen_ai.tool.call.arguments", NOT_RECORDED),
        result=end.get("gen_ai.tool.call.result", NOT_RECORDED),
        error_type=end.get("error.type"),
        duration_ns=end.get("steadyagent.duration_ns"),
    )


def _model_call(identifier: str, start: dict[str, Any], end: dict[str, Any]) -> ModelCall:
    return ModelCall(
        id=identifier,
        parent_id=(start or end).get("steadyagent.parent_call_id"),
        model=(start or end).get("gen_ai.request.model", NOT_RECORDED),
        finished=bool(end),
        input=start.get("steadyagent.model_call.input", NOT_RECORDED),
        output=end.get("steadyagent.model_call.output", NOT_RECORDED),
        response_model=end.get("gen_ai.response.model", NOT_RECORDED),
        input_tokens=end.get("gen_ai.usage.input_tokens", NOT_RECORDED),
        output_tokens=end.get("gen_ai.usage.output_tokens", NOT_RECORDED),
        cache_read_tokens=end.get("gen_ai.usage.cache_read.input_tokens", NOT_RECORDED),
        cache_write_tokens=end.get("gen_ai.usage.cache_write.input_tokens", NOT_RECORDED),
        error_type=end.get("error.type"),
        duration_ns=end.get("steadyagent.duration_ns"),
    )
