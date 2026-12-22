"""Criterion 12: owner-only files, and recordings that git does not pick up."""

import os
import shutil
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from steadyagent import Recorder, load_run

GIT = shutil.which("git")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows permissions are not decided yet")
def test_c12_new_folders_and_files_are_owner_only(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        with Recorder(tmp_path / "new" / "deeper" / ".steadyagent").run(task="t") as run:
            pass
    finally:
        os.umask(old)
    created = [tmp_path / "new", *(tmp_path / "new").rglob("*")]
    assert run.path in created
    assert len(created) == 6  # four folders, .gitignore, one run
    for path in created:
        expected = 0o700 if path.is_dir() else 0o600
        assert stat.S_IMODE(path.stat().st_mode) == expected, path


def test_c12_existing_folders_keep_their_permissions(tmp_path: Path) -> None:
    folder = tmp_path / ".steadyagent"
    folder.mkdir()
    folder.chmod(0o750)
    with Recorder(folder).run(task="t"):
        pass
    assert stat.S_IMODE(folder.stat().st_mode) == 0o750


def git(folder: Path, *arguments: str) -> str:
    assert GIT is not None
    done = subprocess.run(  # noqa: S603 - fixed program, arguments come from this file
        [GIT, *arguments], cwd=folder, capture_output=True, text=True, check=True
    )
    return done.stdout


@pytest.mark.skipif(GIT is None, reason="git is not installed")
def test_c12_git_add_all_does_not_stage_recordings(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet")
    (tmp_path / "agent.py").write_text("print()")
    with Recorder(tmp_path / ".steadyagent").run(task="t") as run:
        pass
    assert run.path.exists()
    git(tmp_path, "add", "-A")
    assert git(tmp_path, "diff", "--cached", "--name-only").split() == ["agent.py"]


@pytest.mark.skipif(GIT is None, reason="git is not installed")
def test_c12_a_project_folder_given_as_the_folder_is_not_ignored(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet")
    (tmp_path / "agent.py").write_text("print()")
    with Recorder(tmp_path).run(task="t") as run:
        pass
    assert run.path.exists()
    (tmp_path / "later.py").write_text("print()")
    git(tmp_path, "add", "-A")
    assert git(tmp_path, "diff", "--cached", "--name-only").split() == ["agent.py", "later.py"]


def test_c12_a_runs_folder_that_is_not_ours_is_left_alone_and_the_user_is_warned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    runs.chmod(0o755)
    with Recorder(tmp_path).run(task="t") as run:
        run.finish(outcome="success")
    assert load_run(run.path).complete
    assert [path.name for path in runs.iterdir()] == [run.path.name]
    assert stat.S_IMODE(runs.stat().st_mode) == 0o755
    assert "git" in capsys.readouterr().err


def test_c12_threads_creating_the_folder_together_all_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for attempt in range(20):
        recorder = Recorder(tmp_path / str(attempt))
        barrier = threading.Barrier(8)

        def record(recorder: Recorder = recorder, barrier: threading.Barrier = barrier) -> Path:
            barrier.wait()
            with recorder.run(task="t") as run:
                pass
            return run.path

        with ThreadPoolExecutor(8) as pool:
            paths = [task.result() for task in [pool.submit(record) for _ in range(8)]]
        assert all(load_run(path).complete for path in paths)
        assert [path.name for path in (tmp_path / str(attempt)).iterdir()] == ["runs"]
    assert capsys.readouterr().err == ""


def test_default_folder_is_under_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with Recorder().run(task="t") as run:
        monkeypatch.chdir("/")  # an agent that changes folder must not lose its record
    assert run.path.parent == tmp_path / ".steadyagent" / "runs"
    assert load_run(run.path).complete


def test_c12_a_failed_start_leaves_no_folders_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(descriptor: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    recorder = Recorder(tmp_path)
    tool = recorder.tool(lambda: 1)
    with recorder.run(task="t"), monkeypatch.context() as patch:
        patch.setattr(os, "write", full)
        assert tool() == 1
    monkeypatch.setattr(os, "write", full)
    with Recorder(tmp_path / "other").run(task="t"):
        assert tool() == 1
    assert list((tmp_path / "other").iterdir()) == []
