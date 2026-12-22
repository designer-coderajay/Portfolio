"""Block every network socket in this process (criterion 13).

An audit hook sees attempts made from C code and from any thread. Attempts are also remembered,
because the recorder swallows its own errors: raising alone could hide one.
"""

import socket
import sys

attempts: list[str] = []

_BLOCKED = {
    "socket.bind",
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyaddr",
    "socket.gethostbyname",
    "socket.sendmsg",
    "socket.sendto",
}


def _hook(event: str, args: tuple[object, ...]) -> None:
    # asyncio needs a local socket pair to wake its loop, so creating AF_UNIX sockets stays allowed.
    network = event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6)
    if event in _BLOCKED or network:
        attempts.append(event)
        raise RuntimeError(f"network use is blocked in tests: {event}")


def install() -> None:
    """Block sockets for the rest of this process. An audit hook cannot be removed."""
    sys.addaudithook(_hook)
