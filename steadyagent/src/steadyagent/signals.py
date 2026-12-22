"""Tell an exception raised by the agent's own signal handler from an error of the recorder.

A timeout built on `signal.alarm` can fire while the recorder is working. Its exception then passes
through the recorder's code and must reach the agent.
"""

import inspect
from types import FrameType


def is_from_signal_handler(error: BaseException) -> bool:
    """Whether the exception came out of a signal handler.

    Python calls a handler with a signal number and the frame it interrupted. So in the traceback, a
    handler is a frame called with a number and then the frame just before it. This is not certain:
    a handler that changes its own arguments is missed.
    It calls no other Python function, because it may run close to the recursion limit.
    """
    step = error.__traceback__
    before: FrameType | None = None
    while step is not None:
        if before is not None:
            code, variables = step.tb_frame.f_code, step.tb_frame.f_locals
            given = [variables.get(name) for name in code.co_varnames[: code.co_argcount]]
            if code.co_flags & inspect.CO_VARARGS:
                rest = variables.get(code.co_varnames[code.co_argcount + code.co_kwonlyargcount])
                given += rest if type(rest) is tuple else ()
            for number, frame in zip(given, given[1:], strict=False):  # noqa: RUF007 - see above
                if frame is before and type(number) is int:
                    return True
        before, step = step.tb_frame, step.tb_next
    return False
