# steadyagent

> Working name. Status: **early**. The recorder (Step 1) is built and reviewed, and waits for acceptance. Nothing is released,
> and names and the file format may still change.

A Python library for developers who build AI agents. It records what an agent does, then uses
that one record to test reliability, check the tests themselves, block risky actions, notice
quality drops and report cost per successful task.

Only the recording part exists today. [docs/roadmap.md](docs/roadmap.md) lists the rest.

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
