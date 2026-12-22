"""Criterion 8: threads and tasks never mix runs up, and calls pair up correctly."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import child
import pytest

from steadyagent import Recorder, Run, SteadyagentWarning, load_run

THREADS = TASKS = 8


def test_c08_runs_in_threads_and_tasks_never_mix(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path)

    @recorder.tool
    def leaf(label: str) -> str:
        return "leaf " + label

    @recorder.tool
    async def branch(label: str) -> str:
        await asyncio.sleep(0)
        in_task = leaf(label)
        assert await asyncio.to_thread(leaf, label) == in_task
        return "branch " + label

    async def one_run(label: str) -> None:
        with recorder.run(task=label) as run:
            await asyncio.gather(branch(label + "/a"), asyncio.to_thread(leaf, label + "/b"))
            run.finish(outcome="success", output=label)

    gate = threading.Barrier(THREADS)

    async def repeat(thread: int) -> None:
        for number in range(100):
            gate.wait()  # all threads start each round together
            await asyncio.gather(*(one_run(f"{number}-{thread}-{n}") for n in range(TASKS)))

    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(lambda thread: asyncio.run(repeat(thread)), range(THREADS)))

    paths = list((tmp_path / "runs").glob("*.jsonl"))
    assert len(paths) == 100 * THREADS * TASKS
    labels = set()
    for path in paths:
        record = load_run(path)
        assert record.complete, record.reasons
        assert record.output == record.task
        labels.add(record.task)
        assert len(record.tool_calls) == 4
        by_id = {call.id: call for call in record.tool_calls}
        for call in record.tool_calls:
            label = call.arguments["label"]
            assert label[:-2] == record.task
            assert call.result == f"{call.name} {label}"
            if call.name == "leaf" and label.endswith("/a"):
                assert by_id[str(call.parent_id)].arguments == call.arguments
            else:
                assert call.parent_id is None
    assert len(labels) == len(paths)


def test_c08_wrapped_threads_and_tasks_in_one_run_are_all_recorded(recorder: Recorder) -> None:
    @recorder.tool
    def echo(value: int) -> int:
        return value

    @recorder.tool
    async def async_echo(value: int) -> int:
        await asyncio.sleep(0)
        return value

    def work(run: Run, number: int) -> None:
        for step in range(5):
            assert echo(number * 100 + step) == number * 100 + step
            with run.model_call(model="fake-1", input=number) as call:
                call.finish(output=number)

    async def tasks() -> None:
        await asyncio.gather(*(async_echo(10_000 + n) for n in range(TASKS)))

    for _ in range(100):
        with recorder.run(task="t") as run, ThreadPoolExecutor(THREADS + 1) as pool:
            jobs = [pool.submit(run.wrap(work), run, number) for number in range(THREADS)]
            jobs.append(pool.submit(run.wrap(asyncio.run), tasks()))
            for job in jobs:
                job.result()
        record = load_run(run.path)
        assert record.complete, record.reasons
        assert len(record.tool_calls) == THREADS * 5 + TASKS
        assert all(call.result == call.arguments["value"] for call in record.tool_calls)
        assert len({call.arguments["value"] for call in record.tool_calls}) == THREADS * 5 + TASKS
        assert len(record.model_calls) == THREADS * 5
        assert all(call.output == call.input for call in record.model_calls)
        run.path.unlink()


def test_c08_wrap_keeps_the_parent_and_the_other_context(recorder: Recorder) -> None:
    @recorder.tool
    def inner() -> None: ...

    @recorder.tool
    def outer() -> None:
        with ThreadPoolExecutor(1) as pool:
            pool.submit(run.wrap(inner)).result()

    async def in_loop() -> str:
        inner()
        return "async result"

    with recorder.run(task="t") as run:
        outer()
        with ThreadPoolExecutor(1) as pool:
            wrapped = run.wrap(in_loop)
            assert pool.submit(lambda: asyncio.run(_as_coroutine(wrapped))).result() == (
                "async result"
            )
            with pytest.warns(SteadyagentWarning, match="outside"):
                pool.submit(inner).result()  # the pool thread is left as it was found
    calls = load_run(run.path).tool_calls
    assert [call.name for call in calls] == ["outer", "inner", "inner"]
    assert calls[1].parent_id == calls[0].id
    assert calls[2].parent_id is None


async def _as_coroutine(function: object) -> object:
    assert callable(function)
    return await function()


def test_c08_a_plain_thread_pool_does_not_follow_the_run_and_warns(recorder: Recorder) -> None:
    @recorder.tool
    def lost() -> int:
        return 1

    with (
        recorder.run(task="t") as run,
        ThreadPoolExecutor(1) as pool,
        pytest.warns(SteadyagentWarning, match="lost"),
    ):
        assert pool.submit(lost).result() == 1
    assert load_run(run.path).tool_calls == ()


FORK = """
import os, sys, threading, time
from steadyagent import Recorder
recorder = Recorder(sys.argv[1])

@recorder.tool
def work(size): return size

with recorder.run(task="t") as run:
    print(run.path, flush=True)
    stop = False
    def busy():
        while not stop: work("x" * 1000)
    thread = threading.Thread(target=run.wrap(busy))
    thread.start()
    for _ in range(20):
        child = os.fork()
        if child == 0:
            work(1)
            run.__exit__(None, None, None)
            os._exit(0)
        for _ in range(500):
            if os.waitpid(child, os.WNOHANG)[0]: break
            time.sleep(0.01)
        else:
            os.kill(child, 9)
            print("a forked child hung", flush=True)
            break
    stop = True
    thread.join()
    if len(sys.argv) > 2: os._exit(0)
    run.finish(outcome="failure")
"""


@pytest.mark.skipif(not hasattr(__import__("os"), "fork"), reason="needs fork")
def test_a_forked_child_neither_hangs_nor_ends_the_run(tmp_path: Path) -> None:
    for arguments in ([], ["killed"]):
        code, out, _ = child.run(FORK, str(tmp_path), *arguments, warnings="ignore")
        assert code == 0
        path, *rest = out.splitlines()
        assert rest == []
        record = load_run(path)
        assert not record.complete  # its events repeat the parent's numbers, so this is visible
        assert record.outcome == ("interrupted" if arguments else "failure")
