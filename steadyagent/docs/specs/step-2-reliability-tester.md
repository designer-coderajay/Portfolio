# Step 2: Reliability tester

- Status: **Approved** by the user on 2026-12-23 (draft 2)
- Reviewed by: security-engineer and eval-scientist (draft 1). The coordinator checked draft 2 and calculated its new numbers.
- No library code exists yet. The calculations used SciPy; the library's own code must reproduce them.

## Goal

A developer runs an agent many times per task with one call, and learns how often it really succeeds, with a
range that says how unsure the number is. Every planned run is accounted for.

## Not in this step

Parallel runs, comparing versions, a pytest plugin, a command line, resuming, retries, prices, AI judges,
sandboxing, stopping a hung agent, partial scores, detecting caches or fixed seeds, and ranges other than 95%.

## What already exists

Most of this. Repeated runs and the "all k runs succeed" number are not new.

| Tool | Already does | Gap for us |
|---|---|---|
| [Inspect AI](https://inspect.aisi.org.uk/metrics.html) | Repeats, all-k success, intervals that respect groups, crash recovery, resuming. **More than this step will** | Agent must be an Inspect task. Failed samples stop the evaluation or, if tolerated, are [not scored](https://inspect.aisi.org.uk/handling-errors.html) unless `score_on_error` is set |
| [Passk](https://github.com/sainikethkosaraju/Passk) | Intervals, version comparison, coverage simulation | Reads Inspect logs only |
| [AgentProbe](https://pypi.org/project/agentprobe-eval/) | Repeats, pass rates, version comparison | Leaves errored runs out. Describes no intervals |
| [evalstats](https://github.com/ritwikjha92/evalstats) | All-k success, intervals and paired comparison from true/false lists | Does not run agents |
| [promptfoo](https://www.promptfoo.dev/docs/usage/command-line/), [DeepEval](https://deepeval.com/docs/evaluation-flags-and-configs), [pytest-repeat](https://github.com/pytest-dev/pytest-repeat), [flaky](https://github.com/box/flaky) | Repeat or retry a test | No intervals described in the pages read |

**Options.** Using Inspect with Passk is the least work, but the agent must be rewritten and Step 1 records go unused.
Statistics over Step 1 files alone is smallest, but a run that never started leaves no file and vanishes unseen.
**Recommended:** a small runner, check and statistics for plain Python agents. The README sends anyone who uses
Inspect, or needs a sandbox, to Inspect.

## Interface

```python
from steadyagent import Attempt, Recorder, measure

recorder = Recorder()


@recorder.tool
def refund(bank: FakeBank, order_id: str) -> str: ...


def agent(attempt: Attempt) -> str:
    reply = my_agent(attempt.input, bank=attempt.state)  # calls refund()
    attempt.run.finish(outcome="success", output=reply)  # what the agent claims
    return reply


def check(attempt: Attempt) -> bool:  # what really happened
    return attempt.state.refunds == EXPECTED[attempt.task_id]


# setup makes a fresh world for every run; the agent and check see it as attempt.state
result = measure(agent, setup=new_bank, check=check, tasks=FIVE_TASKS, runs=20, recorder=recorder)
print(result)
assert result.these_tasks.success.low >= 0.5
```

- `tasks` maps task IDs to inputs. `runs` is per task. Everything shown is required. If repeats are harmless, say so
  with `setup=None`; otherwise real side effects would repeat by default.
- `recorder` must be the one the tools belong to. The agent must not open its own run, or its calls and claim go there.
- Options: `all_of=3`, `max_total_runs=100` (at most 10,000), `agent_version`, `random_sample=False`.
- `Attempt` has `task_id`, `number`, `input`, `state`, `run` and, for `check`, `output`. Its printed form shows only task
  ID and number, because pytest prints objects when a test fails.
- `load_result(path)` rebuilds the result from disk. Results hold only what the file holds: per run the task ID,
  number, run ID, verdict, claim, error type and whether the Step 1 record is complete.
- Step 1 gets one small addition: `Run.claim`, the outcome last given to `finish`.

The assertion needs about 61 of 100 passes, which an agent that truly passes 80% almost always reaches. With 2 tasks
x 10 runs it would fail one time in five. Rerunning a test until it passes makes its range wrong.

## Behaviour

**Refused before any run:**

- `runs` missing or below `all_of`, no tasks, or more planned runs than `max_total_runs`. The message states the plan.
- A task ID or `agent_version` that is not text, is empty, has control characters, or that Step 1 would hide.
- An input that cannot be deep-copied, a generator function, an `async` setup or check, an unwritable file.
- A call from inside a running event loop, as in a notebook. The message suggests `asyncio.to_thread`.
- A call while another `measure` is under way in this process, so also a nested one.

**Each run**, one at a time in the caller's thread: copy the input, `setup`, the agent inside a Step 1 run, then `check` after
that run has ended. All of it happens in a fresh copy of the caller's context, so context variables do not leak
between runs. An `async` agent gets its own event loop. Every task runs once, then every task again. Nothing is
retried, and results never stop the experiment.

### Verdicts

| Verdict | When | Then |
|---|---|---|
| **passed** | `check` returned exactly `True` | go on |
| **failed** | `check` returned exactly `False`, or the agent raised, including a timeout or `SystemExit`. `check` is not called after an error | go on |
| **undecided** | Copying, `setup` or `check` raised; `check` returned anything else; the agent returned an awaitable or generator, so it never really ran | **stop** |
| **undecided** | Interrupted, the process died, or the run never started | |

Stopping keeps a broken check from using up the budget. The result says why it stopped.

The rate is passed runs divided by **planned** runs. The low end of a range counts undecided runs as failed, the high end
as passed. They are never left out. An incomplete Step 1 record is counted and shown, but does not change the verdict.

**Claims** are success, failure or none, and never affect the rate. `finish("unknown")` is none. If the agent claims success
and then raises, the run failed and the claim is still success. **Claimed success but failed** gets its own line.

### Stopping and storage

One file per call in `.steadyagent/experiments/`, with Step 1's line format, permissions and git protection. It holds the
plan and the result fields above, but no inputs, outputs, states or error messages. The plan is written first, a start
line before each run, an end line after its check, and a last line with the reason if it stopped early.

- **Ctrl-C** sets a stop flag and is then passed on as usual. The flag is checked before every run, so an agent that swallows
  the interruption cannot keep the budget burning. The run is undecided, the file's path is written to standard
  error, and the caller gets `KeyboardInterrupt`. The previous handler is put back. A `KeyboardInterrupt` raised
  by the agent itself is treated the same way.
- **Off the main thread** Python allows no handler. Ctrl-C then reaches the main thread only, and the experiment runs on until
  it finishes or the process ends. The documentation says so beside `asyncio.to_thread`.
- **Disk full:** no new run starts. The returned result uses what is in memory and says the file is incomplete.
- **Process killed:** finished verdicts load, and the rest are undecided.
- **Forked child** that returns from the agent: it writes nothing and exits at once with `os._exit`.
- **Loading** accepts regular files only, at most 10,000 planned runs, and run IDs of 32 hex digits. A damaged line or two end
  lines that disagree make that run undecided. A damaged plan raises `RunLoadError`.

Everything printed is escaped, including error type names.

## The numbers

Tasks count equally. For `c` passes in `n` runs, the chance that all `k` (`all_of`) runs pass is estimated as `C(c,k) / C(n,k)`,
the unbiased estimate given in the body of the [tau-bench paper](https://arxiv.org/abs/2406.12045).

| Number | Question it answers | 95% range: exact binomial with |
|---|---|---|
| Success, one task | How often does it pass this task? | `n` trials |
| All k, one task | How often would k runs all pass? | Success range to the power `k`; low end never above the estimate |
| Success, **these tasks** | How often does it pass, averaged over exactly these `T` tasks? | `T x n` trials |
| All k, these tasks | The same, for k runs | `T x floor(n/k)` trials |
| Both, **tasks in general** | What about new tasks of the same kind? | `T` trials: each task counts once |

"Exact binomial" is the Clopper-Pearson interval. For mean score `m`, `N` trials and `x = m x N`, it runs from the 2.5% point of
Beta(`x`, `N-x+1`) to the 97.5% point of Beta(`x+1`, `N-x`); 0 if `x = 0`, 1 if `x = N`. `x` need not be whole.

- **It never collapses.** 10 of 10 gives 69.2% to 100%; 0 of 10 gives 0% to 30.9%. A t interval or a bootstrap has zero
  width when all tasks score the same.
- **It covers at least 95%, so it is wide.** [Brown, Cai and DasGupta](https://doi.org/10.1214/ss/1009213286) recommend Wilson or
  Jeffreys for small samples. Those are narrower but can fall below 95%.
- **What is proven.** One task: yes. Success on these tasks: yes, by [Hoeffding, 1956](https://doi.org/10.1214/aoms/1177728178). All k,
  and tasks in general: **no proof**. The reviewer's worst-case search found no failure: lowest 97.0% for tasks in
  general (up to 20 tasks) and 97.5% for all k (up to 10 tasks). Neither did the exact calculation for criterion 13.
- **Tasks in general** appears only with `random_sample=True`, by which the developer states that the tasks were drawn at
  random. It is wide: 56.3% to 94.3% for 20 tasks averaging 80%, and 29% to 100% for 3 perfect tasks. Only more
  tasks narrow it. Pooling all runs to answer this question can be badly wrong.
- **Many tasks:** each range is right at least 95% of the time by itself, so up to about one task in 20 can miss.

**Comparing versions comes later.** Overlapping ranges do not show that versions are equal. A proper comparison pairs the same
tasks ([Miller, 2024](https://arxiv.org/abs/2411.00640)) and needs its own tests. The file keeps what it will need.

## Text output and demo

Low ends round down and high ends up. `100%` is printed only when it is exact, otherwise `>99%`; `0%` likewise with `<1%`. With one
task there are no summary rows. This example has `random_sample=True`; the last digits may shift with rounding.

```text
3 tasks x 10 runs = 30 planned. 19 passed, 11 failed, 0 undecided.

Task             Passed  Undecided  Success (95% range)   3 in a row (95% range)
refund-ok        10/10       0      100%  (69% to 100%)   100%  (33% to 100%)
refund-tool       9/10       0       90%  (55% to >99%)    70%  (17% to >99%)
refund-too-late   0/10       0        0%  (0% to 31%)       0%  (0% to 3%)
These 3 tasks    19/30       0       63%  (43% to 81%)     57%  (22% to 87%)
Tasks in general                     63%  (8% to 99%)      57%  (5% to 98%)

Claimed success but failed: 10 of 29 claims of success.
Failures: 10 by the check, 1 PaymentError.
```

`examples/reliability_demo.py` simulates agents with true success rates of 95%, 80% and 50%, one of which always claims
success. It is offline, free and seeded, and prints the true rates beside the measured ones.

## Acceptance criteria

1. Every refused case raises with zero calls to setup, agent and check.
2. The agent is called exactly `T x n` times in the stated order, also when every call raises. Changing the input or a
   context variable in one run is not seen by the next.
3. Every verdict case above has a test, and verdicts always sum to `T x n`. After each case marked **stop**, the agent is not
   called again. `1`, `"yes"`, `None` and an awaitable from `check` are undecided, as is `lambda a: async_agent(a)`.
4. Every claim case above has a test. Always claiming success but failing the check scores 0%, with every run on the
   claimed-success line. Claiming failure but passing scores 100%.
5. After Ctrl-C no new run starts, `KeyboardInterrupt` reaches the caller, the path is shown and the old handler is back. This
   includes normal and `async` agents that catch `BaseException` or `CancelledError`. Off the main thread, a normal
   experiment gives the same result and the handler is never touched.
6. After a kill at 50 random points, a file whose plan was written loads with `T x n` runs, and every fully written verdict is
   there and unchanged. A forked child adds nothing to the file and starts no run.
7. With a simulated full disk after any write, no new run starts and the result says the file is incomplete.
8. `load_result` after a normal or early-stopped call equals the returned result. Oversized plans, bad run IDs, damaged lines
   and paths that are not regular files follow the rules above.
9. A fake secret in input, output, state or an error message never appears in the experiment file, the printed result, or the
   printed form of `Attempt`. One used as a task ID or version is refused. Control characters in an error type name are
   escaped. Permissions and `git add -A` behave as in Step 1, criterion 12.
10. The range function matches a saved SciPy table to 1e-8: at least 200 rows, N from 1 to 10,000, whole and fractional `x`, both
    extremes. The script and SciPy version are saved. The tests do not need SciPy.
11. All-k estimates equal counting every choice of k runs, for all `c <= n <= 8`. No estimate is outside its own range.
12. Coverage for one task is at least 95% for n of 3, 5, 10 and 20 and true rates of 1% to 99% in 1% steps.
13. Coverage is at least 95% in every combination of 3, 10 or 20 tasks, 5 or 10 runs, and `k` of 1 or 3, for:
    - **these tasks**, with true rates: all 90%; evenly spaced from 10% to 90%; all 100% but one 0%; all 99% but one 20%
    - **tasks in general**, with rates drawn from: 90% always; Beta(2,1); Beta(0.5,0.5); 100% with chance 0.9, else 0%; 99% with
      chance 0.95, else 20%
14. **A wrong method is caught.** The "these tasks" range used for "tasks in general" covers less than 85% with 20 tasks x 10 runs,
    `k` of 1, and rates of 100% with chance 0.9, else 0%. Expected: about 29%.
15. **Ranges are not needlessly wide.** For 20 tasks x 10 runs, mean width for success on these tasks is at most 0.120 with all
    rates at 80%. With all at 90%, it is at most 0.24 for these tasks with `k` of 3, 0.31 for success on tasks in general,
    and 0.42 for tasks in general with `k` of 3.
16. For all T up to 3 and n up to 4, the low end equals the one with every undecided run failed, and the high end the one with
    every undecided run passed. With half of each task's failures (rounded up) made undecided, criterion 13 still holds.
17. "Tasks in general" is absent unless `random_sample=True`. Summary rows are absent for one task. 299 of 300 does not print as
    100%, and undecided counts are shown.
18. No runtime dependency is added, the suite passes with sockets blocked, and the demo prints the same twice.

Criteria 12 to 16 are **calculated exactly**, by adding up every possible outcome, with a tolerance of 1e-9 and no simulation. Together
they take at most 30 seconds in CI. If one fails, the method changes, not the pass mark.
A SciPy calculation on 2026-12-23 met criteria 13 to 15 and the coverage part of 16; the lowest coverage was 95.6%.

## Limits

- The ranges are right only if runs do not affect each other, which the library cannot check. Use `setup`, switch caches
  off, do not fix the seed, and use test accounts, never real payments.
- Runs share one process. A hard crash ends the experiment, though the file survives. An agent without its own timeout can
  hang it. An alarm one run leaves set can go off in a later one. An agent that installs its own Ctrl-C handler
  bypasses ours.
- The maximum counts agent runs, not money. One run can make many model calls.
- A wrong check gives a wrong rate. Step 3 tests checks. Adding runs until the number looks good makes the ranges wrong.

## Decided by the user

On 2026-12-23: build this small version although Inspect AI covers most of it; count crashes, timeouts and unreachable
models as failures; compare versions in a later step; run one at a time for now. See
[decision 0003](../decisions/0003-small-reliability-tester.md).

## Sources

All read 2026-12-23. No tool was installed or run.

- **Full page:** Inspect AI metrics and error handling, Passk README, AgentProbe 0.2.0 on PyPI, DeepEval flags.
- **Parts:** promptfoo command line, tau-bench paper (all-k passage in the body), Miller (abstract, clustering, pairing).
- **Abstract only:** Hoeffding; Brown, Cai and DasGupta.
- **README extracts through a tool:** pytest-repeat, flaky, evalstats (also a search excerpt), and
  [Stepfork](https://github.com/utsab345/stepfork), which replays saved responses and does not re-run the agent.

## Decisions made while building

The approved text above is unchanged. Where it left room, or did not work as written, the code does this.

**These narrow what was approved. The user has not agreed to them yet:**

1. Ctrl-C is watched only if Python code would handle it at that moment. If the program ignores Ctrl-C (`SIG_IGN`,
   as after `nohup`), it goes on being ignored. If Ctrl-C kills the program at once (`SIG_DFL`), it still does,
   and the file survives. If a handler from outside Python is in place, it stays, because Python could not put it back.
2. With an `async` agent, "passed on as usual" means what `asyncio.run` does: the first Ctrl-C cancels the agent at
   its next `await`, and the second raises `KeyboardInterrupt`. An `async` agent that blocks without `await` needs two.
3. While the library's own code, the recorder's cleaning function or asyncio's start and shutdown is working, the first
   Ctrl-C is held back until that is done, usually a moment. A second one is never held back. If the second lands
   there, the last run can lack its end line, and the path may not be shown. Two that land in asyncio's
   shutdown can leave a loop open.
4. A `KeyboardInterrupt` that the agent raises itself, without Ctrl-C, inside an exception group counts as a failed run,
   and the runs go on.
5. A task ID or version is also refused if it has more than 200 characters, or other characters that do not print, such
   as marks that change the direction of text, or spaces other than the ordinary one. A few real words and joined emoji
   need such marks.
6. A run needs both its start and its end line to count when loaded. An end whose start is damaged is undecided.
7. A claim made in a run that the agent opened itself is not seen. If no run has a claim, the text says so. If only
   some are missing, it shows only in the number of claims.
8. Error type names are cut after 200 characters, and files above 128 MiB are not loaded. No experiment with such
   names is that large.
9. If a background task of an `async` agent forks, the child may run the rest of the agent before it ends, as `asyncio`
   does without this library. Whatever the agent does after that point, such as a payment, then happens twice. The
   verdicts and the number of runs stay right.

**These add to it or settle a detail:**

10. `setup` is called with no arguments, and `check` with the `Attempt`. `output` is None until the agent has returned.
    `Attempt` cannot be changed, only what it holds.
11. The Step 1 record of each run holds the task ID as its task, and not the input, because nobody asked for the input to
    be stored. Tools and model calls are recorded as always.
12. `these_tasks` is always there, so the example works with one task too. It then holds the scores of that task.
    `tasks_in_general` is None without `random_sample=True`, and with one task.
13. If `setup` returns a coroutine, it never ran. This counts like an error in `setup` and stops the experiment.
14. The estimate between the two ends of a range counts undecided runs as failed, also for "k in a row". The text says so if
    there are any. If no run has a verdict, the text shows a dash and not 0%; the `estimate` field is still 0.
15. "Claimed success but failed" counts undecided runs that claimed success separately.
16. If the file cannot be created or the plan cannot be written, the `OSError` reaches the caller. Later on, a failed
    write stops the experiment. If only a Step 1 record fails, the runs go on and the record counts as incomplete.
17. At the end the file is read back. If it is gone or does not hold the result, `file_complete` is false. The last line of an
    experiment that stopped early holds the number of ended runs, so a run removed from it shows when loading.
18. When a file has no reason for stopping but some runs have no end, `stopped` says so.
19. A forked child that comes back from any of the caller's code, also from a background task, ends at once. Its exit
    code is 0 if it returned, the code given to `sys.exit`, or 1 after another error. Output it had not flushed is
    lost. For background tasks, see 9.
20. The process may have one `measure` at a time, but a forked child may start its own.
21. With `all_of=1` the text leaves out the second column, which would repeat the first. Task IDs above 40 characters are
    printed without their middle.
22. pytest prints the arguments of every function in a traceback, and so the inputs. The functions that refuse a plan are
    hidden from it. `pytest --full-trace` and `--showlocals` can still show them.
23. The high end of 0 of 10 is 30.85%, which the text above rounds up to 30.9%.

**Limits found while building,** besides those above:

- A timeout that the caller sets around the whole `measure` usually goes off inside a run. It counts as one failed
  run, and the experiment goes on. So does `pytest.fail` inside the agent.
- `result.stopped` and `error_type` can hold control characters. `print(result)` escapes them.
- Like `asyncio.run`, an `async` agent leaves the thread without a current event loop.
- An agent that changes `attempt.run.id` damages the Step 1 record of that run, which then counts as incomplete. The
  result and the experiment file stay right.
