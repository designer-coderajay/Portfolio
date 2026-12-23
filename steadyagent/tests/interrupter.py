"""Raise a signal at any one place where Python can run a signal handler.

Python runs handlers when a function starts, after a call of a function written in C, and when a
loop goes back. This uses the trace function that coverage also uses, so it needs its own process.
"""

import dis
import signal
from pathlib import Path
from types import CodeType, FrameType
from typing import Any

import steadyagent

SOURCE = str(Path(steadyagent.__file__).parent)

# These parts of Python can discard the exception themselves. They run while a tool is decorated.
NOT_OURS = ("enum.py", "<frozen _collections_abc>")

names: dict[CodeType, dict[int, str]] = {}


class Interrupter:
    """Raises the signal at the given point, counted from 1. `place` says where that was.

    Only code of the library counts, and what it calls outside the file `caller`.
    """

    def __init__(self, point: int, number: signal.Signals, caller: str, times: int = 1) -> None:
        self.number = number
        self.times = times
        self.caller = caller
        self.left = point
        self.place = ""
        self.last: dict[FrameType, str] = {}
        self.returned = False

    def trace(self, frame: FrameType, event: str, _: Any) -> Any:
        if self.place:
            return None
        if event == "call":
            if not self.inside_library(frame):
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
                    for _ in range(self.times):
                        signal.raise_signal(self.number)
        return self.trace

    def inside_library(self, frame: FrameType | None) -> bool:
        while frame is not None:
            if frame.f_code.co_filename.startswith(SOURCE):
                return True
            if frame.f_code.co_filename == self.caller:
                return False
            frame = frame.f_back
        return False
