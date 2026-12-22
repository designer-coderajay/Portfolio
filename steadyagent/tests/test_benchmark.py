"""Criterion 14: the benchmark reports everything the spec asks for."""

import subprocess
import sys

import child


def test_c14_the_benchmark_reports_all_the_required_facts() -> None:
    script = str(child.ROOT / "benchmarks" / "tool_call_overhead.py")
    done = subprocess.run(  # noqa: S603 - our own interpreter and file
        [sys.executable, script, "--calls", "20", "--processes", "2"],
        capture_output=True,
        text=True,
        check=True,
    )
    for fact in ("Machine:", "Load average", "Python:", "2 fresh processes", "Payload", "Calls"):
        assert fact in done.stdout
    for column in ("Undecorated median", "Added median (range)", "Added p95 (range)"):
        assert column in done.stdout
    rows = [line for line in done.stdout.splitlines() if line.startswith("| ") and "KB" in line]
    assert len(rows) == 5
    assert all("| 20 |" in row for row in rows)
    assert sum("10 remembered secrets" in row for row in rows) == 1
