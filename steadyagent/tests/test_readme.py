"""The README examples run as written and do what the text says."""

import math
import re
from pathlib import Path

import child

from steadyagent.intervals import average_rate

README = (child.ROOT / "README.md").read_text()
RECORD, MEASURE = re.findall(r"```python\n(.*?)```", README, re.S)


def test_the_readme_example_runs(tmp_path: Path) -> None:
    code = RECORD
    done = child.run("import os, sys; os.chdir(sys.argv[1])\n" + code, str(tmp_path))
    assert done == (0, "success True\nrefund {'order_id': '42', 'amount': 10.0} refunded 42\n", "")
    assert len(list((tmp_path / ".steadyagent" / "runs").glob("*.jsonl"))) == 1


def test_s2_c18_the_readme_example_prints_what_the_readme_shows(tmp_path: Path) -> None:
    code = "import os, sys; os.chdir(sys.argv[1])\n" + MEASURE
    (shown,) = re.findall(r"It prints:\n\n```text\n(.*?)```", README, re.S)
    assert child.run(code, str(tmp_path)) == (0, shown, "")
    assert len(list((tmp_path / ".steadyagent" / "experiments").glob("*.jsonl"))) == 1


def test_s2_c18_the_readme_says_how_often_its_assertion_fails() -> None:
    def low(passed: int) -> float:
        return average_rate([passed // 5 + (i < passed % 5) for i in range(5)], [0] * 5, 20, 1).low

    needed = min(passed for passed in range(101) if low(passed) >= 0.5)
    assert f"needs {needed} of 100" in " ".join(README.split())
    for truth in (75, 70, 65):
        fails = sum(
            math.comb(100, c) * (truth / 100) ** c * (1 - truth / 100) ** (100 - c)
            for c in range(needed)
        )
        rounded = f"{100 * fails:.1f}%" if fails < 0.01 else f"{100 * fails:.0f}%"
        assert f"{truth}% agent fails it {rounded} of the time" in " ".join(README.split())
