"""Step 2, criteria 17 and 18, and the parts of 9 about printed text."""

import asyncio
import re
import socket
import subprocess
import sys
from importlib.metadata import requires
from pathlib import Path

import child
import no_network
import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_s2_measure import Boom, run

from steadyagent import Attempt, Recorder, Result, RunResult


class PaymentError(Exception):
    pass


def result_of(counts: dict[str, tuple[int, int]], runs: int, **changes: object) -> Result:
    """Build a result from the number of passed and undecided runs of each task."""
    verdicts = {
        task: ["passed"] * passed + ["undecided"] * undecided + ["failed"] * runs
        for task, (passed, undecided) in counts.items()
    }
    options = {
        "path": Path("experiment.jsonl"),
        "task_ids": tuple(counts),
        "runs_per_task": runs,
        "all_of": 3,
        "agent_version": None,
        "random_sample": False,
        "runs": tuple(
            RunResult(task, n + 1, "0" * 32, verdicts[task][n], "success", None, True)
            for n in range(runs)
            for task in counts
        ),
        "stopped": None,
        "file_complete": True,
        **changes,
    }
    return Result(**options)  # type: ignore[arg-type]


SPEC = child.ROOT / "docs" / "specs" / "step-2-reliability-tester.md"
(EXAMPLE,) = re.findall(r"```text\n(.*?)```", SPEC.read_text(), re.S)


def test_s2_c17_the_example_in_the_spec(recorder: Recorder) -> None:
    def agent(attempt: Attempt) -> None:
        if (attempt.task_id, attempt.number) == ("refund-tool", 4):
            raise PaymentError
        attempt.run.finish("success")

    result = run(
        recorder,
        agent,
        tasks=dict.fromkeys(["refund-ok", "refund-tool", "refund-too-late"]),
        runs=10,
        random_sample=True,
        check=lambda attempt: attempt.task_id != "refund-too-late",
    )
    assert str(result) + "\n" == EXAMPLE


def test_s2_c17_tasks_in_general_only_when_drawn_at_random() -> None:
    counts = {"a": (5, 0), "b": (3, 0)}
    without = result_of(counts, 5)
    assert without.tasks_in_general is None
    assert "general" not in str(without)
    drawn = result_of(counts, 5, random_sample=True)
    assert drawn.tasks_in_general is not None
    assert drawn.tasks_in_general.success.low < drawn.these_tasks.success.low
    assert "Tasks in general" in str(drawn)


def test_s2_c17_one_task_has_no_summary_rows() -> None:
    result = result_of({"only": (7, 0)}, 10, random_sample=True)
    assert "These" not in str(result)
    assert "general" not in str(result)
    assert result.tasks_in_general is None
    assert str(result).startswith("1 task x 10 runs = 10 planned. 7 passed, 3 failed")
    # The numbers for "these tasks" are then those of the only task.
    assert result.these_tasks == result.tasks["only"]


def shown(passed: int, runs: int, undecided: int = 0) -> str:
    row = str(result_of({"t": (passed, undecided)}, runs, all_of=1)).splitlines()[3]
    return " ".join(row.split()[3:])


def test_s2_c17_only_exact_results_print_as_all_or_nothing() -> None:
    assert shown(300, 300) == "100% (98% to 100%)"
    assert shown(299, 300) == ">99% (98% to >99%)"
    assert shown(1, 300) == "<1% (<1% to 2%)"
    assert shown(0, 300) == "0% (0% to 2%)"
    assert shown(1000, 1000) == "100% (99% to 100%)"
    assert shown(299, 300, undecided=1) == ">99% (98% to 100%)"
    assert shown(0, 300, undecided=299) == "0% (0% to >99%)"


def test_s2_c17_nothing_measured_does_not_look_like_zero() -> None:
    assert shown(0, 300, undecided=300) == "- (0% to 100%)"
    text = str(result_of({"a": (0, 5), "b": (0, 5)}, 5, random_sample=True))
    assert text.count("-  (0% to 100%)") == 8
    assert " 0%  (" not in text
    assert "Undecided runs count as failed in the first number and the low end" in text


def test_s2_c17_a_long_task_id_does_not_stretch_the_table() -> None:
    first, second = "x" * 150 + "-first", "x" * 150 + "-second"
    text = str(result_of({first: (5, 0), second: (4, 0), "c": (5, 0)}, 5))
    assert max(map(len, text.splitlines())) < 130
    labels = [line.split()[0] for line in text.splitlines()[3:5]]
    assert labels == ["x" * 19 + "..." + name[-18:] for name in (first, second)]


def test_s2_c17_all_of_above_three_reaches_the_result_and_the_text(recorder: Recorder) -> None:
    result = run(recorder, lambda attempt: None, check=lambda a: a.number != 1, runs=10, all_of=5)
    assert result.these_tasks.all_of.estimate == pytest.approx(0.5)  # C(9, 5) / C(10, 5)
    assert result.tasks["a"].all_of.estimate == pytest.approx(0.5)
    assert "5 in a row (95% range)" in str(result)


@pytest.mark.parametrize("half", [530, 540, 600])
def test_s2_c17_a_large_all_of_can_be_printed(half: int) -> None:
    """The estimate is then so small that it is close to the smallest number a float can hold."""
    result = result_of({"a": (half, 0), "b": (0, 0)}, 2 * half, all_of=half)
    assert result.passed == half
    assert result.these_tasks.all_of.low == 0
    assert f"{half} in a row" in str(result)


@given(st.integers(1, 400).flatmap(lambda runs: st.tuples(st.integers(0, runs), st.just(runs))))
def test_s2_c17_printed_ends_never_claim_more_than_the_numbers(case: tuple[int, int]) -> None:
    passed, runs = case
    rate = result_of({"t": (passed, 0)}, runs, all_of=1).tasks["t"].success
    text = shown(passed, runs)
    estimate, low, high = re.fullmatch(r"(\S+) \((\S+) to (\S+)\)", text).groups()  # type: ignore[union-attr]
    assert (estimate == "100%") == (passed == runs)
    assert (estimate == "0%") == (passed == 0)
    assert (low == "0%") == (rate.low == 0)
    assert (high == "100%") == (rate.high == 1)
    if low[0] not in "<>":
        assert int(low[:-1]) / 100 <= rate.low + 1e-12
    if high[0] not in "<>":
        assert int(high[:-1]) / 100 >= rate.high - 1e-12


def test_s2_c17_undecided_runs_are_shown() -> None:
    result = result_of({"a": (3, 7), "b": (10, 0)}, 10)
    text = str(result)
    assert "13 passed, 0 failed, 7 undecided" in text
    assert text.splitlines()[3].split()[:3] == ["a", "3/10", "7"]
    assert result.tasks["a"].success.high == 1
    assert result.these_tasks.success.high == 1
    assert "Failures" not in text
    # A claim of success in an undecided run is neither confirmed nor refuted.
    assert "Claimed success but failed: 0 of 20 claims of success, 7 undecided." in text


def test_s2_c17_an_incomplete_file_is_shown() -> None:
    text = str(result_of({"a": (3, 0)}, 3, file_complete=False, path=Path("x\n\x1b[2J.jsonl")))
    assert "The file is incomplete: x\\n\\x1b[2J.jsonl" in text


def test_s2_c17_without_a_row_for_k_when_k_is_one() -> None:
    assert "in a row" not in str(result_of({"a": (3, 0)}, 3, all_of=1))


def test_s2_c17_the_printed_form_is_short() -> None:
    result = result_of({"a": (30, 0), "b": (20, 0)}, 100)
    assert repr(result) == (
        "<Result: 2 tasks x 100 runs = 200 planned. 50 passed, 150 failed, 0 undecided.>"
    )


def test_s2_c09_control_characters_in_an_error_type_name_are_escaped(recorder: Recorder) -> None:
    kind = type("Bad\x1b[2J\nName\u202e", (Boom,), {})

    def agent(attempt: Attempt) -> None:
        raise kind

    result = run(recorder, agent)
    assert "12 Bad\\x1b[2J\\nName\\u202e." in str(result)
    assert "\x1b" not in str(result) + repr(result) + repr(result.runs)

    def setup() -> None:
        raise kind

    stopped = run(recorder, lambda attempt: None, setup=setup)
    assert "setup raised Bad\\x1b[2J\\nName\\u202e" in str(stopped)
    assert "\x1b" not in str(stopped) + repr(stopped)


def test_s2_c18_no_runtime_dependency_was_added_and_sockets_are_blocked(recorder: Recorder) -> None:
    async def agent(attempt: Attempt) -> None:
        await asyncio.sleep(0)

    assert not requires("steadyagent")
    assert "scipy" not in sys.modules
    assert run(recorder, agent).passed == 12  # asyncio needs no network socket
    with pytest.raises(RuntimeError, match="blocked"):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    no_network.attempts.clear()


def test_s2_c18_the_demo_prints_the_same_twice(tmp_path: Path) -> None:
    def demo(folder: Path) -> str:
        folder.mkdir()
        done = subprocess.run(  # noqa: S603 - our own interpreter and file
            [sys.executable, str(child.ROOT / "examples" / "reliability_demo.py")],
            cwd=folder,
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stderr == ""
        assert len(list((folder / ".steadyagent" / "experiments").glob("*.jsonl"))) == 3
        return done.stdout

    first = demo(tmp_path / "1")
    assert first == demo(tmp_path / "2")
    for truth in ("95%", "80%", "50%", "12.5%"):
        assert f"true rate {truth}," in first
    assert "of 30 ranges of single tasks miss the true rate" in first
