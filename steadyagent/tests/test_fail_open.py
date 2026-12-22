"""Criterion 9: a broken recorder never changes what the agent does."""

import io
import os
import sys
from pathlib import Path
from typing import Any

import child
import pytest

from steadyagent import Recorder, RunLoadError, load_run

DEMO = """
import sys
from refund_agent import run_demo
from steadyagent import Recorder
{before}
recorder = Recorder(sys.argv[1]) if len(sys.argv) > 1 else None
print([(r.reply, r.claimed) for r in run_demo(recorder)])
"""
LIMIT = "import resource; resource.setrlimit(resource.RLIMIT_FSIZE, ({size}, {size}))"


@pytest.fixture(scope="module")
def expected() -> str:
    """What the demo agent does with no recorder at all."""
    code, out, err = child.run(DEMO.format(before=""))
    assert (code, err) == (0, "")
    assert out.count("(") == 3
    return out


def test_c09_a_working_recorder_changes_nothing(tmp_path: Path, expected: str) -> None:
    assert child.run(DEMO.format(before=""), str(tmp_path)) == (0, expected, "")


def test_c09_an_unwritable_folder(tmp_path: Path, expected: str) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    for folder in (str(blocked), str(blocked / "deeper"), "/proc/steadyagent"):
        code, out, err = child.run(DEMO.format(before=""), folder)
        assert (code, out) == (0, expected)
        assert err.count("SteadyagentWarning") == 3  # once for each run
    assert blocked.read_text() == "not a folder"


@pytest.mark.skipif(sys.platform == "win32", reason="needs a file size limit")
@pytest.mark.parametrize("size", [0, 1, 100, 700, 1000, 1500, 1800, 2500])
def test_c09_a_full_disk(tmp_path: Path, expected: str, size: int) -> None:
    """The kernel cuts writes off at `size` bytes, so they fail part way like on a full disk."""
    code, out, err = child.run(DEMO.format(before=LIMIT.format(size=size)), str(tmp_path))
    assert (code, out) == (0, expected)
    assert "SteadyagentWarning" in err
    damaged = 0
    for path in tmp_path.rglob("*.jsonl"):
        try:
            record = load_run(path)
        except RunLoadError:
            continue
        damaged += not record.complete
        assert record.complete or record.reasons
    assert damaged or size < 100


def test_c09_a_disk_that_recovers_leaves_a_gap(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @recorder.tool
    def step(number: int) -> int:
        return number

    real, full = os.write, False

    def write(descriptor: int, data: bytes) -> int:
        if not full:
            return real(descriptor, data)
        if b"checksum" in data:
            return real(descriptor, data[:40])
        raise OSError(28, "No space left on device")

    with recorder.run(task="t") as run:
        step(1)
        monkeypatch.setattr(os, "write", write)
        full = True
        assert step(2) == 2
        full = False
        step(3)
        run.finish(outcome="success")
    record = load_run(run.path)
    assert not record.complete
    assert any("missing" in reason for reason in record.reasons)
    assert [call.arguments["number"] for call in record.tool_calls] == [1, 3]
    assert record.outcome == "success"
    assert capsys.readouterr().err.count("not recorded") == 1


@pytest.mark.parametrize("event", ["model_start", "model_end", "tool_start", "tool_end"])
def test_c09_losing_any_one_event_is_harmless_and_visible(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    @recorder.tool
    def step(number: int) -> int:
        return number

    real, failures = os.write, 0

    def write(descriptor: int, data: bytes) -> int:
        nonlocal failures
        if f'"{event}"'.encode() in data:
            failures += 1
            raise OSError(28, "No space left on device")
        return real(descriptor, data)

    monkeypatch.setattr(os, "write", write)
    with recorder.run(task="t") as run:
        with run.model_call(model="fake-1", input="hello") as call:
            call.finish(output="hi", input_tokens=1, output_tokens=1)
        assert step(2) == 2
        run.finish(outcome="success")
    assert failures > 0
    record = load_run(run.path)
    assert not record.complete
    assert record.reasons


@pytest.mark.parametrize("folder", [3, None, "a\0b", b"bytes"])
def test_c09_a_folder_that_makes_no_sense(folder: Any, capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder(folder)
    tool = recorder.tool(lambda: 5)
    with recorder.run(task="t") as run:
        assert tool() == 5
        run.finish(outcome="success")
    with pytest.raises(RunLoadError):
        load_run(run.path)
    assert "SteadyagentWarning" in capsys.readouterr().err


def test_c09_a_deleted_working_directory(tmp_path: Path) -> None:
    code, out, err = child.run(
        "import os, sys; from steadyagent import Recorder\n"
        "os.chdir(sys.argv[1]); os.rmdir(sys.argv[1])\n"
        "with Recorder().run(task='t') as run: print('ran')",
        str(tmp_path),
    )
    assert (code, out) == (0, "ran\n")
    assert "SteadyagentWarning" in err


@pytest.mark.parametrize("stream", [None, io.TextIOWrapper(io.BytesIO(), encoding="ascii")])
def test_c09_warnings_as_errors_and_no_usable_stderr(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, stream: Any
) -> None:
    if stream is not None:
        stream.close()
    monkeypatch.setattr(sys, "stderr", stream)
    assert recorder.tool(lambda: 1)() == 1


@pytest.mark.parametrize("target", ["datetime", "uuid", "time", "pack", "copy_value", "to_json"])
def test_c09_an_internal_error_is_never_silent(
    recorder: Recorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
    """Break one part of the recorder at a time while a tool and a model call run."""

    @recorder.tool
    def add(a: int, b: int) -> int:
        return a + b

    with recorder.run(task="t") as run:
        with monkeypatch.context() as patch:
            patch.setattr(f"steadyagent.recorder.{target}", None)
            assert add(1, 2) == 3
            with run.model_call(model="fake-1") as call:
                call.finish(output="x", input_tokens=1)
            with pytest.raises(TypeError):
                add(1, None)  # type: ignore[arg-type]
        run.finish(outcome="success")
    record = load_run(run.path)
    assert record.markers or not record.complete
    assert capsys.readouterr().err.count("SteadyagentWarning") == 1


# Runs in a child process because coverage traces the library but not the test. On Python 3.11 that
# tracing itself takes one level of the stack, so the two functions would not be compared fairly.
DEEP = """
import sys
from steadyagent import Recorder, load_run

def leaf(value): return "ok"
def one_frame_more(value): return leaf(value)

recorder = Recorder(sys.argv[1])
recorded = recorder.tool(leaf)
nested = 1
for _ in range(60): nested = [nested]

def at_depth(depth, function):
    try:
        return function(nested) if depth == 0 else at_depth(depth - 1, function)
    except RecursionError:
        return "too deep"

limit, calls = sys.getrecursionlimit(), 0
with recorder.run(task="t") as run:
    for depth in range(limit - 300, limit):
        plain = at_depth(depth, one_frame_more)
        assert at_depth(depth, recorded) == plain, depth
        calls += plain == "ok"
record = load_run(run.path)
intact = [c for c in record.tool_calls if c.finished and c.arguments == {"value": nested}]
assert 0 < len(intact) < calls < 300
assert not record.complete
"""


def test_c09_near_the_recursion_limit_the_tool_still_works_and_losses_show(tmp_path: Path) -> None:
    code, _, err = child.run(DEEP, str(tmp_path))
    assert code == 0, err
    assert err.count("SteadyagentWarning") == 1


def test_c09_an_event_lost_before_it_has_a_number_leaves_a_gap(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tool = recorder.tool(lambda: 1)
    with recorder.run(task="t") as run:
        with monkeypatch.context() as patch:
            patch.setattr(run, "_capture", None)
            assert tool() == 1
        run.finish(outcome="success")
    record = load_run(run.path)
    assert not record.complete
    assert any("missing" in reason for reason in record.reasons)
    assert capsys.readouterr().err.count("SteadyagentWarning") == 1
