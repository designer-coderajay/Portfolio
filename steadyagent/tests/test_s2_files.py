"""Step 2, criteria 6 to 9: the experiment file, when all is well and when it is not."""

import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import child
import pytest
from test_s2_measure import Boom, async_agent, run

from steadyagent import Attempt, Recorder, Result, RunLoadError, RunResult, load_result
from steadyagent.encoding import pack, unpack
from steadyagent.results import MAX_FILE_BYTES, MAX_NAME, end_line, plan_line, start_line

GIT = shutil.which("git")


def by_number(attempt: Attempt) -> bool:
    """A check whose answers differ, so that a mix-up between runs would show."""
    return bool((attempt.number + attempt.input) % 3)


def claims(attempt: Attempt) -> None:
    attempt.run.finish("success" if attempt.number % 2 else "failure")
    if attempt.number == 4:
        raise Boom


def lines_of(result: Result) -> list[bytes]:
    return result.path.read_bytes().splitlines(keepends=True)


def undecided(result: Result) -> list[tuple[str, int]]:
    return [(r.task_id, r.number) for r in result.runs if r.verdict == "undecided"]


# --- Criterion 8: loading ---


def test_s2_c08_a_normal_result_loads_equal(recorder: Recorder) -> None:
    options = {"runs": 5, "random_sample": True, "agent_version": "v1", "all_of": 2}
    result = run(recorder, claims, check=by_number, **options)
    assert {r.verdict for r in result.runs} == {"passed", "failed"}
    assert load_result(result.path) == result
    assert load_result(str(result.path)) == result
    assert str(load_result(result.path)) == str(result)
    assert result.file_complete
    assert (result.agent_version, result.random_sample) == ("v1", True)
    assert (result.runs_per_task, result.all_of) == (5, 2)


@pytest.mark.parametrize("when", [1, 6, 9])
def test_s2_c08_an_early_stopped_result_loads_equal(recorder: Recorder, when: int) -> None:
    def check(attempt: Attempt) -> object:
        nonlocal when
        when -= 1
        return True if when else 1

    result = run(recorder, claims, check=check)
    assert result.stopped is not None
    assert result.file_complete
    assert load_result(result.path) == result


@pytest.fixture
def good(recorder: Recorder) -> Result:
    return run(recorder, claims, check=by_number)


# Lines: the plan, and then a start and an end for each of 12 runs. Run 5 is task "b", number 2.
START, END = 9, 10


def rewrite(result: Result, change: Callable[[list[bytes]], object]) -> Result:
    lines = lines_of(result)
    change(lines)
    result.path.write_bytes(b"".join(lines))
    return load_result(result.path)


def edited(line: bytes, **changes: object) -> bytes:
    """Change fields and give the line a correct checksum, as a careful forger would."""
    fields = unpack(line.rstrip(b"\n"))
    fields.update({f"steadyagent.{name.replace('__', '.')}": v for name, v in changes.items()})
    return pack(fields)


def replace_line(number: int, line: Callable[[bytes], bytes]) -> Callable[[list[bytes]], object]:
    def change(lines: list[bytes]) -> None:
        lines[number] = line(lines[number])

    return change


ONE_RUN_UNDECIDED: dict[str, Callable[[list[bytes]], object]] = {
    "damaged end": replace_line(END, lambda line: line.replace(b"b", b"c", 1)),
    "damaged start": replace_line(START, lambda line: line[:50] + b"\n"),
    "no end": lambda lines: lines.pop(END),
    "no start": lambda lines: lines.pop(START),
    "two ends that disagree": lambda lines: lines.append(edited(lines[END], verdict="undecided")),
    "two starts that disagree": lambda lines: lines.append(edited(lines[START], run__id="0" * 32)),
    "bad run ID": replace_line(END, lambda line: edited(line, run__id="../../etc/passwd")),
    "long run ID": replace_line(START, lambda line: edited(line, run__id="0" * 33)),
    "run ID with a new line": replace_line(END, lambda line: edited(line, run__id="0" * 32 + "\n")),
    "run ID that is a number": replace_line(END, lambda line: edited(line, run__id=5)),
    "the same bad run ID twice": lambda lines: lines.__setitem__(
        slice(START, END + 1), [edited(line, run__id="0" * 33) for line in lines[START : END + 1]]
    ),
    "unknown verdict": replace_line(END, lambda line: edited(line, verdict="great")),
    "unknown claim": replace_line(END, lambda line: edited(line, claim="great")),
    "error type that is a list": replace_line(END, lambda line: edited(line, error_type=[])),
    "completeness as text": replace_line(END, lambda line: edited(line, record_complete="no")),
    "not JSON": replace_line(END, lambda line: b"\xff\x00\n"),
}


@pytest.mark.parametrize("case", ONE_RUN_UNDECIDED)
def test_s2_c08_damage_makes_only_that_run_undecided(good: Result, case: str) -> None:
    loaded = rewrite(good, ONE_RUN_UNDECIDED[case])
    assert undecided(loaded) == [("b", 2)]
    assert not loaded.file_complete
    others = [(a, b) for a, b in zip(good.runs, loaded.runs, strict=True) if a != b]
    assert len(others) == 1


@pytest.mark.parametrize(
    "extra",
    [
        lambda line: edited(line, task_id="z"),
        lambda line: edited(line, number=5),
        lambda line: edited(line, number=0),
        lambda line: edited(line, number=True),
        lambda line: edited(line, event="experiment_plan"),
        lambda line: b"[1, 2]\n",
        lambda line: line[:30],
    ],
)
def test_s2_c08_lines_that_belong_to_no_planned_run(
    good: Result, extra: Callable[[bytes], bytes]
) -> None:
    loaded = rewrite(good, lambda lines: lines.append(extra(lines[END])))
    assert loaded.runs == good.runs
    assert not loaded.file_complete


def test_s2_c08_a_line_there_twice_changes_nothing(good: Result) -> None:
    assert rewrite(good, lambda lines: lines.append(lines[END])).runs == good.runs


def test_s2_c08_later_versions_may_add_fields_and_events(good: Result) -> None:
    def change(lines: list[bytes]) -> None:
        lines[END] = edited(lines[END], cost=5)
        lines.append(edited(lines[END], event="experiment_note"))

    assert rewrite(good, change) == good


BAD_PLANS: dict[str, dict[str, Any]] = {
    "too many runs": {"runs": 3334},
    "a huge number of runs": {"runs": 10**3000},
    "no runs": {"runs": 0},
    "negative runs": {"runs": -4},
    "runs as text": {"runs": "4"},
    "all_of above runs": {"all_of": 5},
    "all_of zero": {"all_of": 0},
    "no tasks": {"task_ids": []},
    "tasks as text": {"task_ids": "abc"},
    "a task ID that is too long": {"task_ids": ["a", "b" * 201]},
    "the same task twice": {"task_ids": ["a", "a", "b"]},
    "a task that is a number": {"task_ids": ["a", 2]},
    "version as a number": {"agent_version": 1},
    "random_sample as a number": {"random_sample": 1},
    "another major version": {"schema_version": "2.0"},
    "schema version as a number": {"schema_version": 1},
    "another event": {"event": "run_start"},
}


@pytest.mark.parametrize("case", BAD_PLANS)
def test_s2_c08_a_plan_that_makes_no_sense_raises(good: Result, case: str) -> None:
    with pytest.raises(RunLoadError):
        rewrite(good, replace_line(0, lambda line: edited(line, **BAD_PLANS[case])))


def test_s2_c08_the_largest_plan_loads(good: Result) -> None:
    names = [f"t{number}" for number in range(100)]
    plan = replace_line(0, lambda line: edited(line, task_ids=names, runs=100))
    assert len(rewrite(good, plan).runs) == 10_000


@pytest.mark.parametrize(
    "change",
    [
        lambda lines: lines.clear(),
        lambda lines: lines.pop(0),
        lambda lines: lines.insert(0, b"\n"),
        replace_line(0, lambda line: line[:-20]),
        replace_line(0, lambda line: line.replace(b'runs":4', b'runs":5')),
        replace_line(0, lambda line: pack({"a": 1})),
    ],
)
def test_s2_c08_a_damaged_plan_raises(good: Result, change: Any) -> None:
    with pytest.raises(RunLoadError):
        rewrite(good, change)


@pytest.mark.skipif(sys.platform == "win32", reason="needs named pipes")
def test_s2_c08_only_regular_files_are_read(good: Result, tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    for path in (tmp_path / "pipe", tmp_path, "/dev/zero", tmp_path / "missing", "a\0b"):
        with pytest.raises(RunLoadError):
            load_result(path)
    with pytest.raises(RunLoadError):
        load_result(next((good.path.parents[1] / "runs").glob("*.jsonl")))
    (tmp_path / "link").symlink_to(good.path)
    assert load_result(tmp_path / "link").runs == good.runs


def test_s2_c08_a_file_larger_than_any_experiment_is_not_read(tmp_path: Path) -> None:
    with (tmp_path / "sparse").open("wb") as file:
        file.truncate(1 << 40)
    with pytest.raises(RunLoadError, match="too large"):
        load_result(tmp_path / "sparse")


def test_s2_c08_the_largest_possible_experiment_is_not_too_large() -> None:
    longest = "\U0001f600" * MAX_NAME  # takes the most bytes in JSON
    run = RunResult(longest, 10_000, "0" * 32, "undecided", "success", longest, False)
    one_run = len(start_line(longest, 10_000, "0" * 32)) + len(end_line(run))
    plan = Result(Path(), (longest,), 1, 1, longest, False)
    assert 10_000 * (one_run + len(plan_line(plan, "0" * 32, "t" * 40))) < MAX_FILE_BYTES


def test_s2_c08_both_lines_of_a_run_removed_from_a_stopped_file_show(recorder: Recorder) -> None:
    def check(attempt: Attempt) -> object:
        return attempt.number != 2 if attempt.number < 4 else None

    result = run(recorder, async_agent, tasks={"a": 1}, runs=5, check=check)
    assert result.failed == 1
    loaded = rewrite(result, lambda lines: lines.__delitem__(slice(3, 5)))
    assert (loaded.failed, loaded.undecided) == (0, 3)
    assert not loaded.file_complete
    assert loaded.stopped == result.stopped


@pytest.mark.parametrize("name", ["id", "path"])
def test_s2_c08_an_agent_that_changes_its_run_changes_no_result(
    recorder: Recorder, name: str
) -> None:
    ids: list[str] = []

    def agent(attempt: Attempt) -> None:
        ids.append(attempt.run.id)
        setattr(attempt.run, name, {"id": "../../etc/passwd", "path": Path("/nowhere")}[name])

    result = run(recorder, agent)
    assert [r.run_id for r in result.runs] == ids
    assert result.file_complete
    assert load_result(result.path) == result
    # The later events of the Step 1 record carry the changed ID, so that record really is damaged.
    assert {r.record_complete for r in result.runs} == {name == "path"}


@pytest.mark.parametrize("how", ["deleted", "replaced", "cut"])
def test_s2_c07_a_file_that_somebody_removed_is_not_called_complete(
    recorder: Recorder, how: str
) -> None:
    def agent(attempt: Attempt) -> None:
        if (attempt.task_id, attempt.number) == ("b", 2):
            (path,) = (recorder._folder / "experiments").glob("*.jsonl")
            if how == "cut":
                os.truncate(path, 100)
                return
            path.unlink()
            if how == "replaced":
                path.write_bytes(b"something else\n")

    result = run(recorder, agent)
    assert result.passed == 12
    assert not result.file_complete
    assert "The file is incomplete" in str(result)


# --- Criterion 6: a killed process ---

# The child says through a pipe what each verdict was, after its line was written.
KILLED = """
import os, sys
from steadyagent import Recorder, measure, load_result

real_write = os.write
def write(descriptor, data):
    done = real_write(descriptor, data)
    if b'"experiment_run_end"' in data:
        real_write(1, data)
    return done
os.write = write

def agent(attempt):
    attempt.run.finish("success", output="x" * 2000)

real_write(1, b"ready\\n")
measure(
    agent, setup=None, check=lambda a: a.input != a.number % 3, tasks={"a": 0, "b": 1},
    runs=40, recorder=Recorder(sys.argv[1]),
)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs SIGKILL")
def test_s2_c06_killing_at_random_moments(tmp_path: Path) -> None:
    source = random.Random(20261223)  # noqa: S311 - test data, not security

    def kill_after(job: tuple[int, int, float]) -> int | None:
        number, verdicts_first, delay = job
        with child.start(KILLED, str(tmp_path / str(number))) as process:
            assert process.stdout is not None
            process.stdout.readline()
            said = [process.stdout.readline() for _ in range(verdicts_first)]
            time.sleep(delay)
            process.kill()
            said += process.stdout.read().splitlines(keepends=True)
        said = [line.rstrip(b"\n") for line in said if line.endswith(b"\n")]
        files = list((tmp_path / str(number) / "experiments").glob("*.jsonl"))
        if not files or b"\n" not in files[0].read_bytes():
            assert said == []
            return None  # killed before the plan was written
        loaded = load_result(files[0])
        assert len(loaded.runs) == 80
        verdicts = {(r.task_id, r.number): r.verdict for r in loaded.runs}
        for line in said:
            end = unpack(line)
            key = (end["steadyagent.task_id"], end["steadyagent.number"])
            assert verdicts.pop(key) == end["steadyagent.verdict"]
        # At most one more: killed between writing the line and telling us.
        assert len([v for v in verdicts.values() if v != "undecided"]) <= 1
        assert loaded.file_complete == (loaded.undecided == 0)
        assert loaded.file_complete or loaded.stopped
        return len(said)

    jobs = [(n, source.randrange(60), source.uniform(0, 0.005)) for n in range(50)]
    with ThreadPoolExecutor(4) as pool:
        finished = list(pool.map(kill_after, jobs))
    # The test proves something only if kills really landed in the middle.
    assert len([count for count in finished if count is not None and 0 < count < 80]) > 25


def test_s2_c06_a_file_cut_at_any_byte_keeps_every_whole_verdict(good: Result) -> None:
    whole = good.path.read_bytes()
    plan = whole.index(b"\n") + 1
    for cut in range(0, len(whole), 7):
        good.path.write_bytes(whole[:cut])
        if cut < plan:
            with pytest.raises(RunLoadError):
                load_result(good.path)
            continue
        loaded = load_result(good.path)
        ended = whole[:cut].count(b'"experiment_run_end"')
        ended -= not whole[:cut].endswith(b"\n") and b'_run_end"' in whole[:cut].split(b"\n")[-1]
        assert loaded.runs[:ended] == good.runs[:ended]
        assert {r.verdict for r in loaded.runs[ended:]} == {"undecided"}
        assert not loaded.file_complete


FORK = """
import asyncio, multiprocessing, os, subprocess, sys, warnings
from steadyagent import Recorder, load_result, measure
warnings.simplefilter("ignore", DeprecationWarning)
parent, how = os.getpid(), sys.argv[2]
endings = {"returns": lambda: None, "raises": lambda: 1 / 0, "exits": lambda: sys.exit(3)}
codes = {"returns": 0, "raises": 1, "exits": 3}

def fork_and_wait():
    child = os.fork()
    if child == 0:
        return endings[how]()
    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == codes[how], status
    return "parent"

def agent(attempt):
    started.append(os.getpid())
    if where == "agent": assert fork_and_wait() == "parent" or os.getpid() != parent
    attempt.run.finish("success")

async def async_agent(attempt):
    await asyncio.sleep(0.001)
    agent(attempt)

def setup():
    if where == "setup": fork_and_wait()

def check(attempt):
    if where == "check": fork_and_wait()
    return True

for chosen in (agent, async_agent):
    for where in ("agent", "setup", "check"):
        started = []
        result = measure(chosen, setup=setup, check=check, tasks={"a": 1}, runs=3,
                         recorder=Recorder(sys.argv[1]))
        print(result.passed, len(started), result.file_complete, load_result(result.path) == result,
              result.path.read_bytes().count(b"\\n"), all(r.record_complete for r in result.runs))
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("how", ["returns", "raises", "exits"])
def test_s2_c06_a_forked_child_writes_nothing_and_starts_no_run(tmp_path: Path, how: str) -> None:
    code, out, err = child.run(FORK, str(tmp_path), how)
    assert (code, err) == (0, "")
    assert out == "3 3 True True 7 True\n" * 6


ASYNC_FORK = """
import asyncio, os, sys, warnings
from steadyagent import Recorder, load_result, measure
warnings.simplefilter("ignore", DeprecationWarning)
parent, (folder, how, ending) = os.getpid(), sys.argv[1:]
codes = {"returns": 0, "raises": 1, "exits": 3}

def note(word):
    os.write(1, f"{word} {'parent' if os.getpid() == parent else 'CHILD'}\\n".encode())

def fork():
    if os.getpid() != parent: return
    child = os.fork()
    if child:
        _, status = os.waitpid(child, 0)
        note(f"code {os.waitstatus_to_exitcode(status) - codes[ending]}")
    elif ending == "exits": sys.exit(3)
    elif ending == "raises": raise SystemExit(1)

async def worker():
    if how == "when cancelled":
        try: await asyncio.sleep(9)
        except asyncio.CancelledError: pass
    fork()

async def agent(attempt):
    note("agent")
    if how == "callback":
        asyncio.get_running_loop().call_soon(fork)
        await asyncio.sleep(0.01)
    elif how == "gather": await asyncio.gather(worker())
    elif how == "group":
        async with asyncio.TaskGroup() as group: group.create_task(worker())
    else:
        asyncio.create_task(worker())
        if how == "when cancelled": await asyncio.sleep(0)

def check(attempt):
    note("check")
    return True

result = measure(agent, setup=None, check=check, tasks={"a": 1}, runs=3, recorder=Recorder(folder))
note("returned")
print(result.passed, result.file_complete, load_result(result.path) == result,
      result.path.read_bytes().count(b"\\n"))
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
@pytest.mark.parametrize("ending", ["returns", "exits"])
@pytest.mark.parametrize("how", ["left behind", "when cancelled", "callback", "gather", "group"])
def test_s2_c06_a_child_forked_in_a_background_task_never_escapes(
    tmp_path: Path, how: str, ending: str
) -> None:
    code, out, err = child.run(ASYNC_FORK, str(tmp_path), how, ending)
    assert (code, err) == (0, "")
    # In a child that returns from the forking function, the agent itself may go on until its end.
    assert "check CHILD" not in out
    assert "returned CHILD" not in out
    assert "agent CHILD" not in out
    assert out.count("agent parent") == out.count("check parent") == out.count("code 0") == 3
    assert out.endswith("returned parent\n3 True True 7\n")


NORMAL_CHILDREN = """
import multiprocessing, os, subprocess, sys
from steadyagent import Recorder, measure

def double(number, answers):
    answers.put(number * 2)

def agent(attempt):
    context = multiprocessing.get_context(attempt.input)
    answers = context.Queue()
    process = context.Process(target=double, args=(21, answers))
    process.start()
    answer = answers.get(timeout=20)
    process.join()
    done = subprocess.run([sys.executable, "-c", "print(1)"], capture_output=True, text=True)
    return answer, process.exitcode, done.stdout

result = measure(agent, setup=None, check=lambda a: a.output == (42, 0, "1\\n"),
                 tasks={"fork": "fork"}, runs=3, recorder=Recorder(sys.argv[1]))
print(result.passed, result.runs[0].error_type)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs fork")
def test_s2_c06_agents_may_use_processes_as_usual(tmp_path: Path) -> None:
    assert child.run(NORMAL_CHILDREN, str(tmp_path)) == (0, "3 None\n", "")


# --- Criterion 7: a full disk ---

WRITES = 1 + 2 * 12  # the plan, and a start and an end for each run


@pytest.mark.parametrize("part", [0, 40])
@pytest.mark.parametrize("fails_at", range(WRITES))
def test_s2_c07_no_new_run_starts_when_the_disk_is_full(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, fails_at: int, part: int
) -> None:
    """From write `fails_at` to the experiment file on, only `part` bytes of a line fit."""
    real, seen, started = os.write, 0, 0

    def write(descriptor: int, data: bytes) -> int:
        nonlocal seen
        if b"steadyagent.checksum" not in data and seen <= fails_at:
            return real(descriptor, data)
        if b'"steadyagent.event":"experiment' in data:
            seen += 1
        if seen <= fails_at:
            return real(descriptor, data)
        if part and len(data) > part:
            return real(descriptor, data[:part])
        raise OSError(28, "No space left on device")

    def agent(attempt: Attempt) -> None:
        nonlocal started
        started += 1

    monkeypatch.setattr(os, "write", write)
    if fails_at == 0:
        with pytest.raises(OSError):
            run(recorder, agent)
        assert started == 0
        return
    result = run(recorder, agent, check=by_number)
    monkeypatch.undo()
    assert started == fails_at // 2
    assert not result.file_complete
    assert "The file is incomplete" in str(result)
    assert len(undecided(result)) == 12 - started
    assert (result.stopped is None) == (started == 12)
    assert result.stopped is None or "could not be written (OSError)" in result.stopped
    loaded = load_result(result.path)
    assert not loaded.file_complete
    whole = (fails_at - 1) // 2  # runs whose end line was written
    assert loaded.runs[:whole] == result.runs[:whole]
    assert {r.verdict for r in loaded.runs[whole:]} == {"undecided"}


def test_s2_c07_only_the_step_1_record_is_lost(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = os.write

    def write(descriptor: int, data: bytes) -> int:
        if b'"run_start"' in data:
            raise OSError(28, "No space left on device")
        return real(descriptor, data)

    monkeypatch.setattr(os, "write", write)
    result = run(recorder, async_agent)
    assert (result.passed, result.file_complete) == (12, True)
    assert {r.record_complete for r in result.runs} == {False}
    assert "12 runs have an incomplete record" in str(result)


def test_s2_c07_an_error_while_closing_does_not_lose_the_result(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.close

    def close(descriptor: int) -> None:
        real(descriptor)
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", close)
        (recorder._folder / "experiments").mkdir(parents=True)
        (recorder._folder / "runs").mkdir()
        result = run(recorder, async_agent, tasks={"a": 1})
    assert load_result(result.path).runs == result.runs
    assert result.passed == 4


# --- Criterion 9: nothing private in the file, and nobody else can read it ---

SECRETS = {name: f"FAKE-{name}-87654321" for name in ("input", "output", "state", "error", "arg")}


@pytest.mark.parametrize("ending", ["passes", "agent raises", "check raises", "setup raises"])
def test_s2_c09_no_secret_is_stored_or_printed(
    recorder: Recorder, capfd: pytest.CaptureFixture[str], ending: str
) -> None:
    printed: list[str] = []

    def boom() -> Exception:
        return Boom(SECRETS["error"], [SECRETS["arg"]])

    def setup() -> dict[str, str]:
        if ending == "setup raises":
            raise boom()
        return {"key": SECRETS["state"]}

    def agent(attempt: Attempt) -> str:
        printed.append(f"{attempt} {attempt!r}")
        if ending == "agent raises":
            raise boom()
        return SECRETS["output"]

    def check(attempt: Attempt) -> bool:
        assert attempt.output == SECRETS["output"]
        printed.append(f"{attempt} {attempt!r}")
        if ending == "check raises":
            raise boom()
        return True

    tasks = {"a": SECRETS["input"], "b": {"deep": [SECRETS["input"]]}}
    result = run(recorder, agent, setup=setup, check=check, tasks=tasks)
    out, err = capfd.readouterr()
    everything = [str(result), repr(result), repr(result.runs), out, err, *printed]
    everything.append(result.path.read_text())
    everything += [path.read_text() for path in (recorder._folder / "runs").glob("*.jsonl")]
    assert "FAKE" not in "".join(everything)
    if ending != "setup raises":
        assert printed[0] == "Attempt(task_id='a', number=1) Attempt(task_id='a', number=1)"


def test_s2_c09_the_file_holds_only_these_fields(good: Result) -> None:
    names = [set(json.loads(line)) for line in lines_of(good)]
    common = {"steadyagent.checksum", "steadyagent.event"}
    plan = {"schema_version", "experiment.id", "time", "task_ids", "runs", "all_of"}
    plan |= {"agent_version", "random_sample"}
    start = {"task_id", "number", "run.id"}
    end = start | {"verdict", "claim", "error_type", "record_complete"}
    assert names[0] - common == {f"steadyagent.{name}" for name in plan}
    assert names[1] - common == {f"steadyagent.{name}" for name in start}
    assert names[2] - common == {f"steadyagent.{name}" for name in end}
    assert all(re.fullmatch("[0-9a-f]{32}", str(r.run_id)) for r in good.runs)


IN_PYTEST = """
import threading
import pytest
from steadyagent import Recorder, measure

SECRET = "-".join(["FAKE", "hunter", "87654321"])
BAD = {
    "a hidden ID": {"tasks": {"password=" + SECRET: 1}},
    "a hidden version": {"tasks": {"a": 1}, "agent_version": "password=" + SECRET},
    "an ID with an escape": {"tasks": {SECRET + chr(27): 1}},
    "a long ID": {"tasks": {SECRET * 20: 1}},
    "an input that cannot be copied": {"tasks": {"a": [SECRET, threading.Lock()]}},
    "too many runs": {"tasks": {"a": SECRET}, "max_total_runs": 3},
    "a check that is no function": {"tasks": {"a": SECRET}, "check": SECRET},
    "an unwritable file": {"tasks": {"a": SECRET}, "recorder": Recorder("/proc/nowhere")},
}

@pytest.mark.parametrize("case", BAD)
def test_refused(case, tmp_path):
    options = {"check": lambda a: True, "recorder": Recorder(tmp_path), "runs": 4, **BAD[case]}
    measure(lambda a: None, setup=None, **options)
"""


def test_s2_c09_pytest_shows_no_secret_when_a_plan_is_refused(tmp_path: Path) -> None:
    (tmp_path / "test_refused.py").write_text(IN_PYTEST)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "test_refused.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert "8 failed" in done.stdout, done.stdout + done.stderr
    assert "would be changed by hiding secrets" in done.stdout
    assert "FAKE-hunter" not in done.stdout + done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows permissions are not decided yet")
def test_s2_c09_new_folders_and_files_are_owner_only(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        result = run(Recorder(tmp_path / "new" / ".steadyagent"), async_agent)
    finally:
        os.umask(old)
    created = [tmp_path / "new", *(tmp_path / "new").rglob("*")]
    assert result.path in created
    assert {path.name for path in created if path.is_dir()} >= {"experiments", "runs"}
    for path in created:
        expected = 0o700 if path.is_dir() else 0o600
        assert stat.S_IMODE(path.stat().st_mode) == expected, path


@pytest.mark.skipif(GIT is None, reason="git is not installed")
def test_s2_c09_git_add_all_does_not_stage_experiments(tmp_path: Path) -> None:
    def git(*arguments: str) -> str:
        assert GIT is not None
        return subprocess.run(  # noqa: S603 - fixed program, arguments come from this file
            [GIT, *arguments], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout

    git("init", "--quiet")
    (tmp_path / "agent.py").write_text("print()")
    assert run(Recorder(tmp_path / ".steadyagent"), async_agent).path.exists()
    git("add", "-A")
    assert git("diff", "--cached", "--name-only").split() == ["agent.py"]


def test_s2_c09_a_folder_that_is_not_ours_is_left_alone_and_the_user_is_warned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "experiments").mkdir()
    (tmp_path / "runs").mkdir()
    result = run(Recorder(tmp_path), async_agent)
    assert [path.name for path in (tmp_path / "experiments").iterdir()] == [result.path.name]
    warned = capsys.readouterr().err
    assert warned.count("git") == 2  # once for each folder
    assert "experiments already existed" in warned
