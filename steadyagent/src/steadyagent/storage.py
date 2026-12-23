"""Append lines to a private file."""

import os
import stat
import uuid
from contextlib import suppress
from pathlib import Path

from steadyagent.signals import is_from_signal_handler

_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | os.O_APPEND
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_BINARY", 0)
)


def _open_private(path: Path) -> int:
    return os.open(path, _FLAGS, 0o600)


def _mode(path: Path) -> int:
    """The type and permissions of what is there, or 0. `Path.is_dir` would swallow a timeout."""
    try:
        return os.stat(path).st_mode
    except (OSError, ValueError) as error:
        if is_from_signal_handler(error):
            raise
        return 0


def _is_folder(path: Path) -> bool:
    return stat.S_ISDIR(_mode(path))


def _make_private_folder(folder: Path) -> None:
    """Create a folder and its missing parents, each open to the owner only."""
    if _is_folder(folder):
        return
    _make_private_folder(folder.parent)
    with suppress(FileExistsError):  # another thread or process was first
        os.mkdir(folder, mode=0o700)


def _make_ignored_folder(folder: Path) -> bool:
    """Make sure the folder for our files exists. Returns False if git may pick up its content.

    A new folder appears together with its `.gitignore`, in one step. So a folder without one was
    made by somebody else, and an ignore file there could hide their work from git.
    """
    if not _is_folder(folder):
        _make_private_folder(folder.parent)
        draft = folder.with_name(f".{folder.name}-{uuid.uuid4().hex}")
        ignore = draft / ".gitignore"
        try:
            draft.mkdir(mode=0o700)
            descriptor = _open_private(ignore)
            try:
                os.write(descriptor, b"*\n")
            finally:
                os.close(descriptor)
            draft.rename(folder)
        except BaseException as error:
            with suppress(OSError):
                ignore.unlink()
            with suppress(OSError):
                draft.rmdir()
            # An OSError may only mean that another thread or process was first.
            if not isinstance(error, OSError) or is_from_signal_handler(error):
                raise
            if not _is_folder(folder):
                raise
    return _mode(folder / ".gitignore") != 0


class RunFile:
    """The file of one run or experiment, only ever appended to. Every method may raise OSError."""

    def __init__(self, folder: Path, identifier: str, kind: str = "runs") -> None:
        self.path = folder / kind / f"{identifier}.jsonl"
        self._descriptor: int | None = None
        self._line_is_open = False
        self.git_may_see_it = False

    def append(self, line: bytes) -> None:
        """Hand one whole line to the operating system, creating the file if needed."""
        if self._descriptor is None:
            self.git_may_see_it = not _make_ignored_folder(self.path.parent)
            self._descriptor = _open_private(self.path)
        # After a write that failed part way, start a new line so only the failed event is lost.
        rest = b"\n" + line if self._line_is_open else line
        self._line_is_open = True
        while rest:
            rest = rest[os.write(self._descriptor, rest) :]
        self._line_is_open = False

    def close(self) -> None:
        """Close the file. A later `append` opens it again."""
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is not None:
            os.close(descriptor)

    def __del__(self) -> None:
        with suppress(Exception):
            self.close()
