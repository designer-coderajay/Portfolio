"""Interrupt the recorder once at every place where Python can run a signal handler.

Run by `test_signals.py` in its own process: it needs the trace function that coverage also uses.
Python runs handlers when a function starts, after a call of a function written in C, and when a
loop goes back. Usage: error name, `clean` or `plain`, folder, first point, step between points.
Prints the number of points tried and then one line for each problem.
"""

import dis
import signal
import sys
import warnings
from pathlib import Path
from types import CodeType, FrameType
from typing import Any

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
SOURCE = str(Path(sys.modules["steadyagent"].__file__ or "").parent)

# These parts of Python can discard the exception themselves. They run while a tool is decorated.
NOT_OURS = ("enum.py", "<frozen _collections_abc>")

names: dict[CodeType, dict[int, str]] = {}


class Interrupter:
    """Raises the signal at the given point, counted from 1. `place` says where that was."""

    def __init__(self, point: int) -> None:
        self.left = point
        self.place = ""
        self.last: dict[FrameType, str] = {}
        self.returned = False

    def trace(self, frame: FrameType, event: str, _: Any) -> Any:
        if self.place:
            return None
        if event == "call":
            if not self.inside_recorder(frame):
                return None
            frame.f_trace_opcodes = True
            self.last[frame] = ""
        elif event == "return":
            self.last.pop(frame, None)
            self.returned = True
        elif event == "opcode":
            code = frame.f_code
            if code not in names:
                names[code] = {step.offset: step.opname for step in dis.get_instructions(code)}
            before, self.last[frame] = self.last[frame], names[code].get(frame.f_lasti, "")
            called = before.startswith("CALL") and not self.returned
            self.returned = False
            if code.co_filename.endswith(NOT_OURS):
                pass
            elif called or before == "RESUME" or before.startswith("JUMP_BACKWARD"):
                self.left -= 1
                if self.left == 0:
                    self.place = f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}"
                    signal.raise_signal(signal.SIGALRM)
        return self.trace

    @staticmethod
    def inside_recorder(frame: FrameType | None) -> bool:
        while frame is not None:
            if frame.f_code.co_filename.startswith(SOURCE):
                return True
            if frame.f_code.co_filename == __file__:
                return False
            frame = frame.f_back
        return False


def handler(number: int, frame: object) -> None:
    raise ERROR


def attempt(point: int) -> tuple[str, list[str]]:
    interrupter = Interrupter(point)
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
