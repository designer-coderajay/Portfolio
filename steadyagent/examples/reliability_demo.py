"""Measure three simulated agents whose true success rate is known.

Everything is invented. The "agents" pay refunds from a fake bank and get some of them wrong by
chance, from a seeded random generator. It is free, needs no network and prints the same every time:

    python examples/reliability_demo.py

The last agent always says that it succeeded. The check looks at the bank instead.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass, field

from steadyagent import Attempt, Recorder, measure

ORDERS = {"lamp": 25, "chair": 40, "desk": 90, "shelf": 35, "mirror": 60}


@dataclass
class FakeBank:
    """A fresh one is made for every run, so no run can see the refunds of another."""

    refunds: list[tuple[str, int]] = field(default_factory=list)


recorder = Recorder()  # writes to .steadyagent/


@recorder.tool
def refund(bank: FakeBank, order: str, amount: int) -> None:
    bank.refunds.append((order, amount))


def simulated_agent(true_rate: float, honest: bool, seed: int) -> Callable[[Attempt], None]:
    """An agent that pays the right amount with this chance, and otherwise ten times as much."""
    chance = random.Random(seed)  # noqa: S311 - a simulation, not security

    def agent(attempt: Attempt) -> None:
        right = chance.random() < true_rate
        amount = attempt.input["amount"]
        refund(attempt.state, attempt.input["order"], amount if right else 10 * amount)
        attempt.run.finish("success" if right or not honest else "failure")

    return agent


def check(attempt: Attempt) -> bool:
    return bool(attempt.state.refunds == [(attempt.input["order"], attempt.input["amount"])])


def percent(rate: float) -> str:
    return f"{round(100 * rate, 1):g}%"


def main() -> None:
    ranges = misses = 0
    tasks = {
        f"refund-{order}": {"order": order, "amount": amount} for order, amount in ORDERS.items()
    }
    for name, true_rate, honest, seed in (
        ("Careful agent", 0.95, True, 1),
        ("Hasty agent", 0.80, True, 2),
        ("Boastful agent", 0.50, False, 3),
    ):
        result = measure(
            simulated_agent(true_rate, honest, seed),
            setup=FakeBank,
            check=check,
            tasks=tasks,
            runs=20,
            recorder=recorder,
        )
        print(f"=== {name} ===")
        for what, truth, rate in (
            ("Success", true_rate, result.these_tasks.success),
            ("3 in a row", true_rate**3, result.these_tasks.all_of),
        ):
            inside = "inside" if rate.low <= truth <= rate.high else "OUTSIDE"
            measured = percent(rate.estimate)
            print(f"{what}: true rate {percent(truth)}, measured {measured}, {inside} the range")
        for task in result.tasks.values():
            for truth, rate in ((true_rate, task.success), (true_rate**3, task.all_of)):
                ranges += 1
                misses += not rate.low <= truth <= rate.high
        print(f"\n{result}\n")
    print(f"{misses} of {ranges} ranges of single tasks miss the true rate.")
    print("One demo does not prove how often the ranges are right. The tests calculate that.")


if __name__ == "__main__":
    main()
