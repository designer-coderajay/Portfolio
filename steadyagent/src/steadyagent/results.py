"""What repeated runs showed: the numbers, the text, and the file they are kept in."""

import math
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any

from steadyagent.encoding import pack, unpack
from steadyagent.intervals import Rate, average_rate, task_rate
from steadyagent.loading import SCHEMA_VERSION, RunLoadError

MAX_PLANNED = 10_000
MAX_NAME = 200  # characters in a task ID, a version or the name of an error type
MAX_FILE_BYTES = 128 << 20  # more than the plan and 10,000 runs can take with such names

_RUN_ID = re.compile("[0-9a-f]{32}")
_PLAN, _START, _END, _STOP = (
    "experiment_plan",
    "experiment_run_start",
    "experiment_run_end",
    "experiment_stop",
)


@dataclass(frozen=True, slots=True)
class RunResult:
    """One planned run.

    `verdict` is `passed`, `failed` or `undecided`. `claim` is what the agent said by itself:
    `success`, `failure` or None. `error_type` names what the agent, `setup` or `check` raised.
    `run_id` is None if the run never started. `record_complete` says whether the Step 1 record of
    the run is complete, and is None if the agent never started, so that there is no record.
    """

    task_id: str
    number: int
    run_id: str | None = None
    verdict: str = "undecided"
    claim: str | None = None
    error_type: str | None = None
    record_complete: bool | None = None


@dataclass(frozen=True, slots=True)
class Scores:
    """Counts of runs, how often one run succeeds, and how often `all_of` runs all succeed."""

    passed: int
    failed: int
    undecided: int
    success: Rate
    all_of: Rate


@dataclass(frozen=True, repr=False)
class Result:
    """What `measure` found. `print` shows it as a table.

    `runs` holds every planned run, in the order planned, also those that never started. `stopped`
    says why the experiment ended early, or is None. `file_complete` is False if something is
    missing from the file at `path` or damaged in it.
    """

    path: Path
    task_ids: tuple[str, ...]
    runs_per_task: int
    all_of: int
    agent_version: str | None
    random_sample: bool
    runs: tuple[RunResult, ...] = ()
    stopped: str | None = None
    file_complete: bool = True

    @cached_property
    def tasks(self) -> dict[str, Scores]:
        """The scores of each task by its ID."""
        scores = {}
        for task_id, (passed, undecided) in self._counts.items():
            success, all_of = (
                task_rate(passed, undecided, self.runs_per_task, k) for k in (1, self.all_of)
            )
            failed = self.runs_per_task - passed - undecided
            scores[task_id] = Scores(passed, failed, undecided, success, all_of)
        return scores

    @cached_property
    def these_tasks(self) -> Scores:
        """The average over exactly these tasks. With one task, the scores of that task."""
        if len(self.task_ids) == 1:
            return self.tasks[self.task_ids[0]]
        return self._average(in_general=False)

    @cached_property
    def tasks_in_general(self) -> Scores | None:
        """What to expect of new tasks of the same kind.

        None unless `random_sample` is true and there is more than one task.
        """
        if len(self.task_ids) == 1 or not self.random_sample:
            return None
        return self._average(in_general=True)

    @property
    def passed(self) -> int:
        """How many runs passed."""
        return self.these_tasks.passed

    @property
    def failed(self) -> int:
        """How many runs failed."""
        return self.these_tasks.failed

    @property
    def undecided(self) -> int:
        """How many planned runs have no verdict."""
        return self.these_tasks.undecided

    @cached_property
    def _counts(self) -> dict[str, tuple[int, int]]:
        """Passed and undecided runs of each task."""
        counts = Counter((run.task_id, run.verdict) for run in self.runs)
        return {task: (counts[task, "passed"], counts[task, "undecided"]) for task in self.task_ids}

    def _average(self, in_general: bool) -> Scores:
        passed, undecided = zip(*self._counts.values(), strict=True)
        success, all_of = (
            average_rate(passed, undecided, self.runs_per_task, k, in_general=in_general)
            for k in (1, self.all_of)
        )
        failed = len(self.runs) - sum(passed) - sum(undecided)
        return Scores(sum(passed), failed, sum(undecided), success, all_of)

    def __repr__(self) -> str:
        return f"<Result: {self._headline()}>"

    def __str__(self) -> str:
        return "\n".join([self._headline(), "", *self._table(), "", *self._remarks()])

    def _headline(self) -> str:
        return (
            f"{plan_in_words(len(self.task_ids), self.runs_per_task)}. "
            f"{self.passed} passed, {self.failed} failed, {self.undecided} undecided."
        )

    def _table(self) -> list[str]:
        rows = [(_short(shown(task_id)), scores) for task_id, scores in self.tasks.items()]
        if len(rows) > 1:
            rows.append((f"These {len(rows)} tasks", self.these_tasks))
        name = max(len("Task"), *(len(label) for label, _ in rows))
        out_of = [f"{s.passed}/{s.passed + s.failed + s.undecided}" for _, s in rows]
        count = max(map(len, out_of))
        passed = max(len("Passed"), count)

        lines: list[tuple[str, Scores | None]]
        lines = [(f"{'Task':<{name}}  {'Passed':<{passed}}  Undecided", None)]
        lines += [
            (f"{label:<{name}}  {text:>{count}}{'':{passed - count}}  {s.undecided:^9}", s)
            for (label, s), text in zip(rows, out_of, strict=True)
        ]
        if self.tasks_in_general:
            blank = name + passed + len("Undecided") + 4
            lines.append((f"{'Tasks in general':<{blank}}", self.tasks_in_general))

        titles = ["Success (95% range)", f"{self.all_of} in a row (95% range)"]
        cells = [titles if s is None else _cells(s) for _, s in lines]
        if self.all_of == 1:
            return [
                f"{start}  {first}" for (start, _), (first, _) in zip(lines, cells, strict=True)
            ]
        width = max(len(first) for first, _ in cells)
        return [
            f"{start}  {first:<{width}}   {second}"
            for (start, _), (first, second) in zip(lines, cells, strict=True)
        ]

    def _remarks(self) -> Iterable[str]:
        claimed = Counter(run.verdict for run in self.runs if run.claim == "success")
        open_claims = f", {claimed['undecided']} undecided" if claimed["undecided"] else ""
        yield (
            f"Claimed success but failed: {claimed['failed']} of {claimed.total()} claims of "
            f"success{open_claims}."
        )
        started = [run for run in self.runs if run.record_complete is not None]
        if started and not any(run.claim for run in started):
            yield "No run made a claim. Only attempt.run.finish(outcome=...) counts as one."
        if self.failed:
            kinds = Counter(run.error_type for run in self.runs if run.verdict == "failed")
            by_check = kinds.pop(None, 0)
            parts = [f"{by_check} by the check"] if by_check else []
            parts += [f"{count} {shown(str(kind))}" for kind, count in kinds.most_common()]
            yield f"Failures: {', '.join(parts)}."
        if incomplete := sum(not run.record_complete for run in started):
            runs = "1 run has" if incomplete == 1 else f"{incomplete} runs have"
            yield f"{runs} an incomplete record. Load them with load_run to see why."
        if self.undecided:
            yield (
                "Undecided runs count as failed in the first number and the low end, and as passed "
                "in the high end."
            )
        if self.stopped is not None:
            yield f"Stopped early: {shown(self.stopped)}"
        if not self.file_complete:
            yield f"The file is incomplete: {shown(str(self.path))}"


def plan_in_words(tasks: int, runs: int) -> str:
    return f"{tasks} task{'s' * (tasks != 1)} x {runs} runs = {tasks * runs} planned"


def shown(text: str) -> str:
    """Escape everything that could move the cursor, hide text or start a new line."""
    return "".join(
        c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text
    )


def _percent(value: float, rounded: Callable[[float], int]) -> str:
    """Never print 0% or 100% for something that is only close to it."""
    percent = rounded(100 * value)
    if percent >= 100 and value < 1:
        return ">99%"
    if percent <= 0 and value > 0:
        return "<1%"
    return f"{percent}%"


def _cells(scores: Scores) -> list[str]:
    measured = scores.passed + scores.failed > 0
    return [_rate(rate, measured) for rate in (scores.success, scores.all_of)]


def _rate(rate: Rate, measured: bool) -> str:
    """Without any verdict there is no estimate, and 0% would look like a measured one."""
    estimate = _percent(rate.estimate, round) if measured else "-"
    low, high = _percent(rate.low, math.floor), _percent(rate.high, math.ceil)
    return f"{estimate:>4}  ({low} to {high})"


def _short(label: str) -> str:
    """Leave out the middle of a long label. Labels often differ at the end."""
    return label if len(label) <= 40 else f"{label[:19]}...{label[-18:]}"


# --- The file: the plan, a start and an end for each run, and the reason if it stopped early ---


def _line(event: str, **fields: object) -> bytes:
    named = {f"steadyagent.{name.replace('__', '.')}": value for name, value in fields.items()}
    return pack({"steadyagent.event": event, **named})


def plan_line(result: Result, experiment_id: str, time: str) -> bytes:
    return _line(
        _PLAN,
        schema_version=SCHEMA_VERSION,
        experiment__id=experiment_id,
        time=time,
        task_ids=result.task_ids,
        runs=result.runs_per_task,
        all_of=result.all_of,
        agent_version=result.agent_version,
        random_sample=result.random_sample,
    )


def start_line(task_id: str, number: int, run_id: str) -> bytes:
    return _line(_START, task_id=task_id, number=number, run__id=run_id)


def end_line(run: RunResult) -> bytes:
    return _line(
        _END,
        task_id=run.task_id,
        number=run.number,
        run__id=run.run_id,
        verdict=run.verdict,
        claim=run.claim,
        error_type=run.error_type,
        record_complete=run.record_complete,
    )


def stop_line(reason: str, ended: int) -> bytes:
    """`ended` is the number of runs with an end, so that a missing one shows."""
    return _line(_STOP, reason=reason, ended=ended)


def every_run(
    task_ids: tuple[str, ...], runs: int, known: dict[tuple[str, int], RunResult]
) -> tuple[RunResult, ...]:
    """List all planned runs in order. Those not known are undecided."""
    planned = ((task_id, number) for number in range(1, runs + 1) for task_id in task_ids)
    return tuple(known.get(run) or RunResult(*run) for run in planned)


def load_result(path: str | os.PathLike[str]) -> Result:
    """Load the result of an experiment, also of one that was interrupted or killed.

    Runs without a whole start and end are undecided, and `file_complete` is then False. So are
    those with a damaged line, or with two that disagree. Raises `RunLoadError` if the path is not
    a regular file that can be read, is larger than any experiment (128 MiB), or if its plan is
    damaged, plans more than 10,000 runs or was written by an unknown major version.
    """
    file = Path(path)
    try:
        if not file.is_file():
            raise RunLoadError(f"{shown(str(file))} is not a regular file")
        if file.stat().st_size > MAX_FILE_BYTES:
            raise RunLoadError(f"{shown(str(file))} is too large for an experiment")
        first, *lines = file.read_bytes().split(b"\n")
    except (OSError, ValueError) as error:
        raise RunLoadError(f"cannot read {shown(str(file))} ({type(error).__name__})") from error
    if not lines:
        raise RunLoadError(f"{shown(str(file))} has no whole plan of an experiment")
    try:
        result = _read_plan(file, first)
    except (ValueError, KeyError, RecursionError) as error:
        raise RunLoadError(f"{shown(str(file))} has no usable plan of an experiment") from error
    return _read_runs(result, lines)


def _read(line: bytes) -> dict[str, Any]:
    return {name.removeprefix("steadyagent."): value for name, value in unpack(line).items()}


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError


def _read_plan(file: Path, line: bytes) -> Result:
    plan = _read(line)
    tasks, runs, all_of = plan["task_ids"], plan["runs"], plan["all_of"]
    _require(plan["event"] == _PLAN and type(plan["schema_version"]) is str)
    _require(plan["schema_version"].split(".")[0] == SCHEMA_VERSION.split(".")[0])
    _require(
        type(tasks) is list and all(type(task) is str and len(task) <= MAX_NAME for task in tasks)
    )
    _require(0 < len(tasks) == len(set(tasks)))
    _require(type(runs) is int and type(all_of) is int and 1 <= all_of <= runs)
    _require(len(tasks) * runs <= MAX_PLANNED)
    _require(type(plan["random_sample"]) is bool)
    _require(plan["agent_version"] is None or type(plan["agent_version"]) is str)
    return Result(file, tuple(tasks), runs, all_of, plan["agent_version"], plan["random_sample"])


def _read_runs(plan: Result, lines: list[bytes]) -> Result:
    planned = every_run(plan.task_ids, plan.runs_per_task, {})
    starts: dict[tuple[str, int], set[RunResult]] = {(r.task_id, r.number): set() for r in planned}
    ends: dict[tuple[str, int], set[RunResult]] = {key: set() for key in starts}
    stopped = expected = None
    whole = lines.pop() == b""  # otherwise the last line was cut off
    for line in lines:
        try:
            fields = _read(line)
            if fields["event"] == _STOP:
                _require(type(fields["reason"]) is str and type(fields["ended"]) is int)
                stopped, expected = fields["reason"], fields["ended"]
            elif fields["event"] in (_START, _END):
                run = _read_run(fields)
                (starts if fields["event"] == _START else ends)[run.task_id, run.number].add(run)
            else:
                _require(fields["event"] != _PLAN)  # others may come from later versions
        except (ValueError, KeyError, RecursionError):
            whole = False
    known = {}
    for key, begun in starts.items():
        ended = ends[key]
        if len(ended) == 1 and {run.run_id for run in begun} == {run.run_id for run in ended}:
            (known[key],) = ended
        elif begun or ended:
            whole = False
            if len(begun) == 1:
                (known[key],) = begun
    runs = every_run(plan.task_ids, plan.runs_per_task, known)
    if expected not in (None, len(known)):
        whole = False
    if stopped is None and any(run.verdict == "undecided" for run in runs):
        whole = False
        stopped = "some runs have no end: the process died, or the file is damaged"
    return replace(plan, runs=runs, stopped=stopped, file_complete=whole)


def _read_run(fields: dict[str, Any]) -> RunResult:
    """Read a start or an end. Raises if a field has a value that is never written there."""
    task_id, number, run_id = fields["task_id"], fields["number"], fields["run.id"]
    _require(type(task_id) is str and type(number) is int)
    _require(type(run_id) is str and bool(_RUN_ID.fullmatch(run_id)))
    if fields["event"] == _START:
        return RunResult(task_id, number, run_id)
    verdict, claim, error_type = fields["verdict"], fields["claim"], fields["error_type"]
    complete = fields["record_complete"]
    _require(verdict in ("passed", "failed", "undecided"))
    _require(claim in (None, "success", "failure"))
    _require(error_type is None or type(error_type) is str)
    _require(complete is None or type(complete) is bool)
    return RunResult(task_id, number, run_id, verdict, claim, error_type, complete)
