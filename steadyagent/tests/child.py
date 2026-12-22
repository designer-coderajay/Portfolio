"""Run Python in a separate process, with sockets blocked there too."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
_BLOCK_SOCKETS = "import no_network; no_network.install()\n"


def start(code: str, *arguments: str, warnings: str = "error") -> subprocess.Popen[bytes]:
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            [str(ROOT / "tests"), str(ROOT / "examples"), os.environ.get("PYTHONPATH", "")]
        ),
    }
    return subprocess.Popen(  # noqa: S603 - our own interpreter and code
        [sys.executable, "-W", warnings, "-c", _BLOCK_SOCKETS + code, *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )


def run(code: str, *arguments: str, warnings: str = "error") -> tuple[int, str, str]:
    with start(code, *arguments, warnings=warnings) as process:
        out, err = process.communicate(timeout=60)
    return process.returncode, out.decode(), err.decode()
