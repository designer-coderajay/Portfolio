"""Measure the time recording adds to one tool call (Step 1, criterion 14).

    uv run python benchmarks/tool_call_overhead.py --processes 10

The same function is called undecorated and decorated in turn, so slow moments on the machine affect
both. The tool does nothing, takes the payload as its argument and returns it. "Added" is the time
of the decorated call minus the time of the undecorated call just before it.

Every case runs in fresh processes, because results differ more between processes than within one.
Without `--processes`, each case runs in only one, which is good for a quick look.
"""

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from steadyagent import Recorder, load_run

# How many invented orders are in the payload, and how many secrets the run has already seen.
CASES = ((1, 0), (10, 0), (100, 0), (1000, 0), (100, 10))


def payload(records: int) -> list[dict[str, object]]:
    """Invented orders: a mix of text, numbers, nesting and names that need checking."""
    return [
        {
            "order_id": f"order-{number:06}",
            "amount": number * 1.25,
            "paid": number % 2 == 0,
            "note": "Left with a neighbour",
            "lines": [{"key": "lamp", "count": 1}],
        }
        for number in range(records)
    ]


def cpu() -> str:
    info = Path("/proc/cpuinfo")
    if info.exists():
        for line in info.read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown CPU"


def measure(records: int, secrets: int, calls: int) -> dict[str, float]:
    """Time one case in this process. Times are in microseconds."""

    def plain(orders: list[dict[str, object]]) -> list[dict[str, object]]:
        return orders

    value = payload(records)
    clock = time.perf_counter_ns
    without, added = [], []
    with tempfile.TemporaryDirectory() as folder:
        recorder = Recorder(folder)
        recorded = recorder.tool(plain)
        seen = {"password": [f"FAKE-{number:02}-NOT-REAL" for number in range(secrets)]}
        with recorder.run(task="benchmark", input=seen) as run:
            for _ in range(calls):
                begin = clock()
                plain(value)
                middle = clock()
                recorded(value)
                end = clock()
                without.append(middle - begin)
                added.append((end - middle) - (middle - begin))
        record = load_run(run.path)
    if not record.complete or len(record.tool_calls) != calls:
        raise SystemExit("the benchmark run was not fully recorded, so its times mean nothing")
    return {
        "size": len(json.dumps(value)),
        "without": statistics.median(without) / 1000,
        "median": statistics.median(added) / 1000,
        "p95": statistics.quantiles(added, n=20)[-1] / 1000,
    }


def measure_in_new_process(records: int, secrets: int, calls: int) -> dict[str, float]:
    case = f"{records},{secrets},{calls}"
    done = subprocess.run(  # noqa: S603 - our own interpreter and file
        [sys.executable, __file__, "--case", case], stdout=subprocess.PIPE, check=True
    )
    result: dict[str, float] = json.loads(done.stdout)
    return result


def spread(values: list[float]) -> str:
    return f"{statistics.median(values):.0f} µs ({min(values):.0f} to {max(values):.0f})"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=1000, help="calls for each case and process")
    parser.add_argument("--processes", type=int, default=1, help="fresh processes for each case")
    parser.add_argument("--case", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.case:
        print(json.dumps(measure(*map(int, options.case.split(",")))))
        return
    load = ", ".join(f"{value:.2f}" for value in os.getloadavg())
    results: dict[tuple[int, int, int], list[dict[str, float]]] = {}
    for _ in range(options.processes):  # one round of all cases at a time, so drift hits them alike
        for records, secrets in CASES:
            case = (records, secrets, options.calls if records < 1000 else min(options.calls, 200))
            results.setdefault(case, []).append(measure_in_new_process(*case))
    print(f"Machine: {cpu()}, {os.cpu_count()} CPUs, {platform.platform()}")
    print(f"Load average at the start: {load}")
    print(f"Python: {platform.python_version()}")
    print(f"Runs: {options.processes} fresh processes for each row")
    print()
    print("| Payload, in and out | Calls | Undecorated median", end="")
    print(" | Added median (range) | Added p95 (range) |")
    print("|---|---|---|---|---|")
    for (_, secrets, calls), rows in results.items():
        label = f"{rows[0]['size'] / 1000:.1f} KB"
        if secrets:
            label += f", {secrets} remembered secrets"
        without = statistics.median(row["without"] for row in rows)
        medians, p95s = [row["median"] for row in rows], [row["p95"] for row in rows]
        print(f"| {label} | {calls} | {without:.2f} µs | {spread(medians)} | {spread(p95s)} |")


if __name__ == "__main__":
    main()
