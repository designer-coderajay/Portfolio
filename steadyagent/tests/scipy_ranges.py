"""Write `scipy_ranges.json`, the reference table for criterion 10 of Step 2.

SciPy is not a dependency of this project. Make the table again in a temporary environment:

    uv run --no-project --with scipy==1.18.1 python tests/scipy_ranges.py
"""

import json
import platform
from pathlib import Path

import scipy  # type: ignore[import-untyped]
from scipy.stats import beta  # type: ignore[import-untyped]

TRIALS = (1, 2, 3, 5, 7, 10, 20, 30, 60, 100, 200, 300, 1000, 3000, 5000, 9999, 10000)


def successes(trials: int) -> list[float]:
    """Both ends, values just inside them, whole numbers, and fractions of the whole."""
    near = (0.0, 1e-6, 0.001, 0.05, 1 / 3, 0.5, 0.999, 1.0, 1.25, 2.0, 4.5)
    inside = {x for x in near if x <= trials}
    inside |= {trials - x for x in inside}
    inside |= {trials * part for part in (0.1, 0.25, 0.5, 0.63, 0.8, 0.9, 0.97)}
    inside |= {float(trials * eighth // 8) for eighth in range(9)}
    return sorted(inside)


def main() -> None:
    rows = []
    for trials in TRIALS:
        for x in successes(trials):
            low = float(beta.ppf(0.025, x, trials - x + 1)) if x > 0 else 0.0
            high = float(beta.ppf(0.975, x + 1, trials - x)) if x < trials else 1.0
            rows.append([trials, x, low, high])
    table = {
        "made_by": "tests/scipy_ranges.py",
        "scipy": scipy.__version__,
        "python": platform.python_version(),
        "columns": ["trials", "x", "low", "high"],
    }
    lines = ",\n".join(json.dumps(row) for row in rows)
    text = json.dumps(table, indent=1).removesuffix("\n}") + f',\n "rows": [\n{lines}\n]}}\n'
    Path(__file__).with_suffix(".json").write_text(text)


if __name__ == "__main__":
    main()
