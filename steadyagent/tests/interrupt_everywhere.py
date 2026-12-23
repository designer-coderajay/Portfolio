"""Interrupt the recorder once at every place where Python can run a signal handler.

Run by `test_signals.py` in its own process: see `interrupter.py`.
Usage: error name, `clean` or `plain`, folder, first point, step between points.
Prints the number of points tried and then one line for each problem.
"""

import signal
import sys
import warnings
from pathlib import Path

from interrupter import Interrupter

from steadyagent import Recorder, load_run


class TimeUp(Exception):
    pass


class TimeUpAsValue(ValueError):
    pass


KINDS: dict[str, type[BaseException]] = {
    kind.__name__: kind for kind in (TimeUp, TimeUpAsValue, TimeoutError, KeyboardInterrupt)
}
ERROR = KINDS[sys.argv[1]]
CLEAN = (lambda value: value) if sys.argv[2] == "clean" else None
FOLDER = Path(sys.argv[3])
FIRST, STEP = int(sys.argv[4]), int(sys.argv[5])


def handler(number: int, frame: object) -> None:
    raise ERROR


def attempt(point: int) -> tuple[str, list[str]]:
    interrupter = Interrupter(point, signal.SIGALRM, __file__)
    reached, ran, run, finished = 0, 0, None, False
    values = {"password": "FAKE-12345678", "text": '{"token": "FAKE-1"}'}

    def body(value: object) -> object:
        nonlocal ran
        ran += 1
        return value

    recorder = Recorder(FOLDER / str(point) / "x", clean=CLEAN)
    tool = recorder.tool(body)
    sys.settrace(interrupter.trace)
    try:
        Recorder(FOLDER).tool(body)
    except ERROR:
        reached += 1
    try:
        with recorder.run(task="t", task_id="i") as run:
            for value in (values, 1):
                try:
                    tool(value)
                except ERROR:
                    reached += 1
            try:
                with run.model_call(model="m", input="x") as call:
                    call.finish(output="y", input_tokens=1)
            except ERROR:
                reached += 1
            try:
                run.finish("success", output={"a": 1})
                finished = True
            except ERROR:
                reached += 1
            tool(3)
    except ERROR:
        reached += 1
    sys.settrace(None)
    if not interrupter.place:
        return "", []

    problems = []
    if reached != 1:
        problems.append("the exception did not reach the agent")
    if run is not None and run.path.exists():
        record = load_run(run.path)
        if record.complete and len(record.tool_calls) < ran:
            problems.append(f"complete with {len(record.tool_calls)} of {ran} tool calls")
        if record.complete and finished != (record.output == {"a": 1}):
            problems.append(f"complete with output {record.output}")
        if record.outcome == "success" and not finished:
            problems.append("success although finish did not return")
    with recorder.run(task="next") as later:
        tool(1)
        with later.model_call(model="m") as call:
            call.finish(output="y")
        later.finish("success", output="z")
    record = load_run(later.path)
    seen = (record.complete, record.task, record.output, len(record.tool_calls))
    if seen != (True, "next", "z", 1) or record.tool_calls[0].parent_id is not None:
        problems.append(f"the next run is wrong: {seen}")
    if [call.output for call in record.model_calls] != ["y"]:
        problems.append("the next run has no model output")
    return interrupter.place, problems


def main() -> None:
    warnings.simplefilter("ignore")
    signal.signal(signal.SIGALRM, handler)
    point, tried, found = FIRST, 0, []
    while True:
        place, problems = attempt(point)
        if not place:
            break
        tried += 1
        found += [f"{point} {place}: {problem}" for problem in problems]
        point += STEP
    print(tried)
    print("\n".join(found))


if __name__ == "__main__":
    main()
