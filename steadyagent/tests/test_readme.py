"""The README example runs as written and does what the text says."""

import re
from pathlib import Path

import child


def test_the_readme_example_runs(tmp_path: Path) -> None:
    (code,) = re.findall(r"```python\n(.*?)```", (child.ROOT / "README.md").read_text(), re.S)
    done = child.run("import os, sys; os.chdir(sys.argv[1])\n" + code, str(tmp_path))
    assert done == (0, "success True\nrefund {'order_id': '42', 'amount': 10.0} refunded 42\n", "")
    assert len(list((tmp_path / ".steadyagent" / "runs").glob("*.jsonl"))) == 1
