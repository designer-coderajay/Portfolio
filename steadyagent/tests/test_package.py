import tomllib
from importlib.metadata import requires
from pathlib import Path

import steadyagent


def test_version_matches_project_file() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"]
    assert steadyagent.__version__ == project["version"]


def test_package_has_no_runtime_dependencies() -> None:
    assert not requires("steadyagent")
