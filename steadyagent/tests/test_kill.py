"""Criterion 6: a killed process never leaves a file that loads as a false success.

`test_c06_a_file_cut_at_any_byte...` in test_loading.py covers every possible cut of one file.
"""

import random
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import child
import pytest

from steadyagent import load_run

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs SIGKILL")

# The child reports through a pipe, before and after each piece of work, what is truly under way.
AGENT = """
import os, sys, time
from steadyagent import Recorder

def say(word): os.write(1, (word + "\\n").encode())

recorder = Recorder(sys.argv[1])

@recorder.tool
def refund(order_id):
    say("in refund")
    time.sleep(0.002)
    say("out")
    return {"order": order_id, "pad": "x" * 5000}

def runs():
    while True:
        with recorder.run(task="Refund", input="y" * 3000) as run:
            say("run " + str(run.path))
            for number in range(3):
                with run.model_call(model="fake-1", input="z" * 2000) as call:
                    say("in fake-1")
                    time.sleep(0.002)
                    call.finish(output="ok", input_tokens=number)
                    say("out")
                refund(str(number))
            say("finishing")
            run.finish(outcome="success", output="done")
"""


def check_last_run(said: list[str]) -> tuple[str, bool]:
    """Compare the last run's file with what the child said it was doing.

    Returns the run's outcome and whether the kill landed inside a call.
    """
    begin = max(index for index, word in enumerate(said) if word.startswith("run "))
    path, during = Path(said[begin].removeprefix("run ")), said[begin + 1 :]
    record = load_run(path)
    if record.outcome == "interrupted":
        assert not record.complete
    else:
        assert (record.outcome, record.outcome_source) == ("success", "reported")
        assert record.complete
        assert "finishing" in during
    in_a_call = bool(during) and during[-1].startswith("in ")
    if in_a_call:
        assert during[-1].removeprefix("in ") in [call.name for call in record.unfinished_calls]
    for word in said[:begin]:
        if word.startswith("run "):
            assert load_run(word.removeprefix("run ")).complete
    return record.outcome, in_a_call


def test_c06_killing_at_random_moments(tmp_path: Path) -> None:
    source = random.Random(20261222)  # noqa: S311 - test data, not security

    def kill_after(job: tuple[int, float]) -> tuple[str, bool]:
        number, delay = job
        with child.start(AGENT + "runs()", str(tmp_path / str(number))) as process:
            assert process.stdout is not None
            first = process.stdout.readline()  # wait until it is really running
            time.sleep(delay)
            process.kill()
            said = (first + process.stdout.read()).decode().splitlines()
        return check_last_run(said)

    jobs = [(number, source.uniform(0, 0.03)) for number in range(60)]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(kill_after, jobs))
    # The test proves something only if kills really landed inside runs, and inside calls.
    assert [outcome for outcome, _ in results].count("interrupted") > 10
    assert [in_a_call for _, in_a_call in results].count(True) > 10


# Kill the process from inside a write, after only part of the line has reached the file.
KILL_IN_WRITE = """
import signal
real_write, seen = os.write, 0

def write(descriptor, data):
    global seen
    if b"steadyagent.checksum" in data:
        seen += 1
        if seen == int(sys.argv[2]):
            real_write(descriptor, data[: int(len(data) * float(sys.argv[3]))])
            os.kill(os.getpid(), signal.SIGKILL)
    return real_write(descriptor, data)

os.write = write
runs()
"""


def test_c06_killing_inside_every_write(tmp_path: Path) -> None:
    points = [(event, part) for event in range(1, 15) for part in ("0", "0.5", "1")]

    def kill_at(point: tuple[int, str]) -> str:
        folder = tmp_path / f"{point[0]}-{point[1]}"
        with child.start(AGENT + KILL_IN_WRITE, str(folder), str(point[0]), point[1]) as process:
            process.communicate(timeout=60)
        assert process.returncode == -signal.SIGKILL
        (path,) = (folder / "runs").glob("*.jsonl")
        record = load_run(path)
        written = point[0] if point[1] == "1" else point[0] - 1
        assert len(record.events) == written
        # Event 1 starts the run, 14 ends it, and in between starts and ends alternate.
        under_way = written % 2 == 0 and written < 14 and written > 0
        assert len(record.unfinished_calls) == under_way
        assert record.complete == (written == 14)
        return record.outcome

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(kill_at, points))
    assert outcomes == ["interrupted"] * 41 + ["success"]
