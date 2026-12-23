# steadyagent

> Working name. Status: **early**. The recorder (Step 1) is done and the reliability tester (Step 2) is being reviewed. Nothing is
> released, and names and the file format may still change.

A Python library for developers who build AI agents. It records what an agent does, then uses
that one record to test reliability, check the tests themselves, block risky actions, notice
quality drops and report cost per successful task.

Recording and measuring reliability exist today. [docs/roadmap.md](docs/roadmap.md) lists the rest.

## Record a run

```python
from steadyagent import Recorder, load_run

recorder = Recorder()  # writes to .steadyagent/runs/


@recorder.tool
def refund(order_id: str, amount: float) -> str:
    return f"refunded {order_id}"


with recorder.run(task="Refund order 42", task_id="refund-basic", agent_version="v1") as run:
    with run.model_call(model="fake-1", input="Refund order 42") as call:
        # call your real model here
        call.finish(output="refund(42)", input_tokens=12, output_tokens=5)
    reply = refund("42", 10.0)
    run.finish(outcome="success", output=reply)

record = load_run(run.path)
print(record.outcome, record.complete)
for tool_call in record.tool_calls:
    print(tool_call.name, tool_call.arguments, tool_call.result)
```

### Secrets: what is hidden and what is not

**Hiding is best effort. For a tool that handles secrets, the reliable way is not to record them:**

```text
@recorder.tool(record_arguments=False, record_result=False)
```

The call itself is still recorded. Otherwise, values under names such as `password`, `api_key`,
`Authorization` or `access_token`, and whole private key blocks (`-----BEGIN ... PRIVATE KEY-----`),
are replaced before anything is written. So is any later copy of them in the same run if it has at
least 8 characters.

**Not caught:**

- **Names that do not say "secret".** `{"value": "..."}`, session IDs, card numbers, a password inside a
  database URL, and names that are often harmless: `pin`, `signature`, `tokens`, `new_pass`, `app_key`,
  `storage_key`.
- **Names and values stored apart.** `{"header_name": "Authorization", "header_value": "..."}`, or a list
  of just two items such as `["password", "..."]`.
- **Text that is not one JSON document.** In JSON inside other text, JSON Lines, `data:` lines and fenced
  code, only a value directly after its name is caught, not a list or object under it. Also not caught:
  a value on the line after its name, YAML blocks, XML, `--password X` and `cfg["password"] = "X"`.
- **The rest of an unquoted value in running text.** After `password: ` or in the middle of a line, hiding
  stops at the first space or punctuation mark. `NAME=value` at the start of a line is hidden to its end.
- **Copies that look different or came first.** A secret written before it was first caught, one that comes
  back encoded in another way such as base64, numbers with a decimal point, single parts of a caught
  `Cookie` or `Digest` header, and keys inside a caught value, as in `{"api_keys": {"SECRET": "ada"}}`.
- **Plain text** that never appeared under a sensitive name.

There is no size limit on captured values, so a 100 MB result is written in full. The switches above help
there too.

`Recorder(clean=function)` runs your own function on a copy of every value before it is written. It
does not see token counts, IDs, outcomes or times. Recordings can still hold private data, so treat
`.steadyagent/` as private.

Hiding goes by name, so it sometimes hides too much. A caught value is hidden for the rest of the run
even if it is an ordinary word: after `{"password": "customer"}`, every "customer" is replaced.
`record.redactions` lists every place.

### Good to know

- The recorder never stops your agent. If it cannot write, it warns once per run, and what was lost
  shows up in `record.complete` and `record.reasons`.
- Only decorated tools are recorded. A tool nobody decorated is invisible.
- `outcome="success"` is what your code claimed. It is not proof.
- Only the type of an exception is stored, because messages often repeat inputs.
- The current run follows `async` tasks and `asyncio.to_thread`, but not ordinary thread pools. Pass
  `run.wrap(function)` to those.
- Values that are not JSON, such as tuples, are stored as a marker with the type name.
- Give the recorder its own folder. It adds a `.gitignore` only to a `runs/` folder it created itself.
- `task_id` and `agent_version` must be text. If one is not, or if hiding or cleaning would change it,
  the recorder warns and stores it as absent, so that two different IDs never look equal.
- A timeout that raises from a signal handler (`signal.alarm`) reaches your agent even while the
  recorder is working, and the run then loads as incomplete if anything was lost. It can be
  lost if the handler reassigns or deletes its own arguments before it raises, if another thread injects
  it, as some timeout packages do, or if it lands just as Python frees a finished run.
- Recording takes time, and more for larger values: see
  [the measurements](docs/benchmarks/step-1.md).

[examples/refund_agent.py](examples/refund_agent.py) is a complete demo that is free and works offline:

```bash
uv run python examples/refund_agent.py
```

## Measure how often it really succeeds

One good run proves little. `measure` runs the agent many times on each task, checks each time what really
happened, and shows the success rate with a range that says how unsure it is.

```python
import random

from steadyagent import Attempt, Recorder, measure

recorder = Recorder()
ORDERS = {"lamp": 25, "desk": 90, "chair": 40, "shelf": 35, "mirror": 60}  # task IDs and inputs
luck = random.Random(1)  # stands in for a model that is sometimes wrong


@recorder.tool
def refund(bank: list[int], amount: int) -> str:
    bank.append(amount)
    return "refunded"


def agent(attempt: Attempt) -> str:
    amount = attempt.input if luck.random() < 0.8 else 0
    reply = refund(attempt.state, amount)
    attempt.run.finish(outcome="success", output=reply)  # what the agent claims
    return reply


def check(attempt: Attempt) -> bool:  # what really happened
    return attempt.state == [attempt.input]


result = measure(
    agent,
    setup=list,  # a fresh, empty bank for every run
    check=check,
    tasks=ORDERS,
    runs=20,
    recorder=recorder,
)
print(result)
assert result.these_tasks.success.low >= 0.5
```

It prints:

```text
5 tasks x 20 runs = 100 planned. 80 passed, 20 failed, 0 undecided.

Task           Passed  Undecided  Success (95% range)   3 in a row (95% range)
lamp            16/20      0       80%  (56% to 95%)     49%  (17% to 84%)
desk            15/20      0       75%  (50% to 92%)     40%  (13% to 77%)
chair           16/20      0       80%  (56% to 95%)     49%  (17% to 84%)
shelf           16/20      0       80%  (56% to 95%)     49%  (17% to 84%)
mirror          17/20      0       85%  (62% to 97%)     60%  (23% to 91%)
These 5 tasks  80/100      0       80%  (70% to 88%)     49%  (30% to 69%)

Claimed success but failed: 20 of 100 claims of success.
Failures: 20 by the check.
```

How to read it:

- **Success** is passed runs divided by planned runs, so undecided runs count as failed in this first number. The
  brackets hold the 95% range: "80% (70% to 88%)" means that the true rate may well be anywhere from 70% to 88%.
  If nothing was decided, a dash stands there instead of a rate.
- **3 in a row** is how often three runs would all succeed. Choose another number with `all_of=`.
- **Failed** means that `check` returned `False` or the agent raised an error, including a timeout. What the agent
  claims never counts. A crash of `setup` or `check`, or any answer other than `True` or `False`, stops the
  experiment.
- **Undecided** runs are those that were stopped or never started. They are never left out: the low end counts them as
  failed, the high end as passed.
- **These tasks** is about exactly the tasks you gave. If you drew them at random from many, add
  `random_sample=True` to see what to expect of new ones. That range is wide, and only more tasks narrow it.

**The assertion** needs 61 of 100 passes. If it fails, the agent is *not shown to be above 50%*. That does not mean
it is below. Better agents fail it too, by bad luck: a true 75% agent fails it 0.1% of the time, a true 70% agent fails
it 2% of the time, and a true 65% agent fails it 17% of the time. With 2 tasks instead of 5, the 70% agent would fail it
30% of the time. The answer is to plan more runs beforehand, not to run it again.

**The ranges are right only if runs do not affect each other, which the library cannot check:**

- Let `setup` make a fresh world for every run. Use test accounts, never real payments: the agent really runs, up to
  `max_total_runs` times (100 unless you change it). That counts runs, not money.
- Switch off caches, and do not fix a real model's seed.
- Do not run it again until the number looks good, and do not retry a failing test. Both make the range wrong.
- Each range is right at least 95% of the time by itself. With 20 tasks, up to about one can miss.
- For three in a row over several tasks, and for tasks in general, this was calculated for many cases but is not
  proven. See [the spec](docs/specs/step-2-reliability-tester.md).

Good to know:

- A timeout that you set around the whole `measure`, such as `signal.alarm`, usually goes off inside a run. It then counts
  as one failed run and the experiment goes on. The same is true of `pytest.fail` inside the agent.
- `print(result)` escapes control characters. `result.stopped` and `error_type` hold the names as they are, so
  escape them yourself before you print them.
- An `async` agent works. Like `asyncio.run`, it leaves the thread without a current event loop.
- Runs happen one at a time. An agent that hangs hangs the experiment, so give it a timeout of its own.
- Pass the recorder that your tools belong to. The agent must not open a run of its own, or its calls and claim
  go there.
- **Ctrl-C** stops the experiment, also if the agent ignores it. What was measured so far is in a file whose path is shown;
  read it with `load_result(path)`. An `async` agent that blocks without `await` needs Ctrl-C twice. If your program
  ignores Ctrl-C, as after `nohup`, the experiment goes on.
- In a notebook, use `await asyncio.to_thread(measure, ...)`. Ctrl-C does not reach an experiment in another
  thread: it runs on until it is finished or the process ends.
- The experiment file holds task IDs, verdicts, claims and error types, but no inputs, outputs or messages. The
  record of each run in `.steadyagent/runs/` holds more; see "Secrets" above.
- Two versions of an agent are not shown to be equal because their ranges overlap. Comparing comes in a later step.

**Use [Inspect AI](https://inspect.aisi.org.uk/) instead** if you already do, or if the agent needs a sandbox. It does most of this and
much more, for agents written as Inspect tasks. This part is for a plain Python function.

[examples/reliability_demo.py](examples/reliability_demo.py) measures three simulated agents whose true success
rate is known:

```bash
uv run python examples/reliability_demo.py
```

## Where to look

| File | What it is for |
|---|---|
| [RULEBOOK.md](RULEBOOK.md) | The rules, the team and the recipe every step follows |
| [docs/roadmap.md](docs/roadmap.md) | The six steps and what "done" means for each |
| [docs/specs/](docs/specs/) | One design per step, approved before any code |
| [docs/benchmarks/](docs/benchmarks/) | Measurements, with the command that made them |
| [docs/decisions/](docs/decisions/) | Why we chose what we chose |
| [.claude/agents/](.claude/agents/) | The five specialist agents |

## Set up

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
make setup
```

```bash
make check
```

## Licence

Apache-2.0
