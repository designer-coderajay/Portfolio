"""The demo agent shows one success, one failed tool and one wrong decision."""

import subprocess
import sys
from pathlib import Path

import child

from steadyagent import load_run


def test_demo_records_a_success_a_failed_tool_and_a_wrong_decision(tmp_path: Path) -> None:
    done = subprocess.run(  # noqa: S603 - our own interpreter and file
        [sys.executable, str(child.ROOT / "examples" / "refund_agent.py")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    records = {
        str(record.task_id): record
        for record in map(load_run, (tmp_path / ".steadyagent" / "runs").glob("*.jsonl"))
    }
    assert set(records) == {"refund-ok", "refund-tool-fails", "refund-too-late"}
    assert all(record.complete for record in records.values())
    assert records["refund-ok"].outcome == "success"

    failed = records["refund-tool-fails"]
    assert failed.outcome == "failure"
    assert [call.error_type for call in failed.tool_calls] == [None, "PaymentError"]

    # The agent claims success, but the record shows it paid out against the 30-day rule.
    wrong = records["refund-too-late"]
    assert (wrong.outcome, wrong.outcome_source) == ("success", "reported")
    order, refund = wrong.tool_calls
    assert order.result["days_since_delivery"] > 30
    assert (refund.name, refund.error_type) == ("refund", None)
    assert "refund-too-late" in done.stdout
