"""A small customer-refund agent, recorded with steadyagent.

Everything is invented: the customers, the orders and the "model", which only replays a script. It
is free, needs no network and does the same every time. Run it, then look in `.steadyagent/runs/`:

    python examples/refund_agent.py

The three runs show a success, a tool that fails, and a wrong decision: a refund paid against the
shop's own 30-day rule, which the agent still reports as a success.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from steadyagent import Recorder, Run, load_run

RULE = "Refund only orders delivered at most 30 days ago."


class PaymentError(Exception):
    """The invented payment service said no."""


ORDERS: dict[str, dict[str, object]] = {
    "1001": {"customer": "Ada Example", "amount": 25.0, "days_since_delivery": 3},
    "1002": {"customer": "Ben Example", "amount": 40.0, "days_since_delivery": 10},
    "1003": {"customer": "Cy Example", "amount": 90.0, "days_since_delivery": 200},
}
ALREADY_REFUNDED = {"1002"}


def look_up_order(order_id: str) -> dict[str, object]:
    return ORDERS[order_id]


def refund(order_id: str, amount: float) -> str:
    if order_id in ALREADY_REFUNDED:
        raise PaymentError(f"order {order_id} was already refunded")
    return f"refunded {amount:.2f} for order {order_id}"


@dataclass(frozen=True)
class Ticket:
    task_id: str
    order_id: str
    message: str


TICKETS = (
    Ticket("refund-ok", "1001", "My lamp arrived broken. Please refund order 1001."),
    Ticket("refund-tool-fails", "1002", "Please refund order 1002."),
    Ticket("refund-too-late", "1003", "I changed my mind about order 1003."),
)


@dataclass(frozen=True)
class Result:
    reply: str
    claimed: str
    record: Path | None = None


def fake_model(prompt: str) -> str:
    """Stand in for a real model. For the third ticket it ignores the rule in its prompt."""
    return "refund" if "days_since_delivery" in prompt else "look_up_order"


def ask(run: Run | None, prompt: str) -> str:
    if run is None:
        return fake_model(prompt)
    with run.model_call(model="scripted-1", input=prompt) as call:
        answer = fake_model(prompt)
        call.finish(output=answer, input_tokens=len(prompt.split()), output_tokens=1)
    return answer


def solve(
    ticket: Ticket,
    look_up: Callable[[str], dict[str, object]],
    pay: Callable[[str, float], str],
    run: Run | None,
) -> Result:
    prompt = f"{RULE}\nCustomer: {ticket.message}"
    amount = 0.0
    while True:
        if ask(run, prompt) == "look_up_order":
            order = look_up(ticket.order_id)
            amount = float(str(order["amount"]))
            prompt += f"\nOrder: {order}"
            continue
        try:
            return Result(pay(ticket.order_id, amount), "success")
        except PaymentError:
            return Result("Sorry, I could not refund that.", "failure")


def run_demo(recorder: Recorder | None) -> list[Result]:
    """Handle every ticket. With no recorder, the same agent runs without being recorded."""
    if recorder is None:
        return [solve(ticket, look_up_order, refund, None) for ticket in TICKETS]
    look_up, pay = recorder.tool(look_up_order), recorder.tool(refund)
    results = []
    for ticket in TICKETS:
        with recorder.run(
            task=ticket.message, task_id=ticket.task_id, agent_version="demo-1"
        ) as run:
            result = solve(ticket, look_up, pay, run)
            run.finish(outcome=result.claimed, output=result.reply)
        results.append(replace(result, record=run.path))
    return results


def main() -> None:
    for result in run_demo(Recorder()):
        if result.record is None:
            continue
        record = load_run(result.record)
        print(f"{record.task_id}: {record.outcome} ({record.outcome_source}), {result.record}")
        for call in record.tool_calls:
            print(f"    {call.name} {call.arguments} -> {call.error_type or call.result}")


if __name__ == "__main__":
    main()
