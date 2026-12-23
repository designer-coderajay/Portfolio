"""Interrupt `measure` once at every place where Python can run a signal handler.

Run by `test_s2_interrupt.py` in its own process; see `interrupter.py`.
Usage: `ctrl-c`, `ctrl-c twice`, `async ctrl-c` or `timeout`, folder, first point, step between
points. A timeout is a handler of the caller that raises an error of its own.
Prints the number of points tried and then one line for each problem.
"""

import io
import signal
import sys
import warnings
from pathlib import Path

from interrupter import Interrupter

from steadyagent import (
    Attempt,
    Recorder,
    Result,
    RunLoadError,
    SteadyagentWarning,
    load_result,
    measure,
)


class TimeUp(Exception):
    pass


KIND = sys.argv[1]
FOLDER = Path(sys.argv[2])
FIRST, STEP = int(sys.argv[3]), int(sys.argv[4])
NUMBER = signal.SIGALRM if KIND == "timeout" else signal.SIGINT
ERROR = TimeUp if KIND == "timeout" else KeyboardInterrupt


def time_up(number: int, frame: object) -> None:
    raise TimeUp


def attempt(point: int) -> tuple[str, list[str]]:
    interrupter = Interrupter(point, NUMBER, __file__, times=1 + (KIND == "ctrl-c twice"))
    recorder = Recorder(FOLDER / str(point))
    late = 0

    @recorder.tool
    def tool() -> int:
        return 1

    def agent(attempt: Attempt) -> None:
        nonlocal late
        late += bool(interrupter.place)
        tool()

    async def async_agent(attempt: Attempt) -> None:
        agent(attempt)

    def go() -> Result:
        return measure(
            async_agent if KIND == "async ctrl-c" else agent,
            setup=dict,
            check=lambda attempt: True,
            tasks={"a": [1]},
            runs=2,
            all_of=1,
            recorder=recorder,
        )

    problems = []
    result, raised, said = None, False, io.StringIO()
    sys.stderr = said
    sys.settrace(interrupter.trace)
    try:
        result = go()
    except ERROR:
        raised = True
    finally:
        sys.settrace(None)
        sys.stderr = sys.__stderr__
    if not interrupter.place:
        return "", []
    for line in said.getvalue().splitlines():
        if not line.startswith("steadyagent: interrupted. Results so far: "):
            problems.append(f"printed: {line}")
    if ERROR is KeyboardInterrupt:
        if not raised:
            problems.append("KeyboardInterrupt did not reach the caller")
        if late:
            problems.append(f"{late} agents started afterwards")
    elif result is not None and result.passed == 2 and result.file_complete:
        problems.append("the timeout vanished")
    if signal.getsignal(signal.SIGINT) is not signal.default_int_handler:
        problems.append("the handler was not put back")
    for path in (FOLDER / str(point) / "experiments").glob("*.jsonl"):
        try:
            load_result(path)
        except RunLoadError:
            if b"\n" in path.read_bytes():
                problems.append("the file does not load")
    try:
        later = go()
        if later.passed != 2 or not later.file_complete:
            problems.append(f"the next one is wrong: {later}")
    except RuntimeError as error:
        problems.append(f"the next one is refused: {error}")
    return interrupter.place, problems


def main() -> None:
    warnings.simplefilter("default")
    warnings.simplefilter("ignore", SteadyagentWarning)  # an event was lost, which is true
    # Python closes a file late if its own code for reading one was interrupted.
    warnings.filterwarnings("ignore", "unclosed file", ResourceWarning)
    signal.signal(signal.SIGALRM, time_up)
    # Not there if this was started in the background of a shell.
    signal.signal(signal.SIGINT, signal.default_int_handler)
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
