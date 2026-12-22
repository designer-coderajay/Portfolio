# Step 1: Recorder and demo agent

- Status: **Draft 2. Not approved. Do not build.**
- Date: 2026-12-22
- Reviewed by: architect, security-engineer, eval-scientist, release-reviewer (draft 1). See the end of this file.

## Goal

A developer adds one line per tool and one block per run, and gets a local record of what the agent
did. Anything missing from that record is reported as missing.

## Not in this step

Blocking actions, replay, exporting tests, scoring, prices, dashboards, sending data anywhere, automatic hooks into agent
frameworks, real model calls.

## Interface

```python
from steadyagent import Recorder, load_run

recorder = Recorder()  # writes to .steadyagent/runs/


@recorder.tool
def refund(order_id: str, amount: float) -> str: ...


with recorder.run(task="Refund order 42", task_id="refund-basic", agent_version="v1") as run:
    with run.model_call(model="fake-1", input=...) as call:
        call.finish(output=..., input_tokens=12, output_tokens=5)
    refund("42", 10.0)
    run.finish(outcome="success", output="Refunded")

record = load_run(run.path)
```

`task_id`, `agent_version`, the run's `input` and `output`, and a free-form `metadata` value are optional. When absent they are stored as
absent, never guessed. Step 2 needs `task_id` to know which runs are repeats of the same task. Step 5
needs `agent_version` to tell a quality drop from a change to the agent.

`@recorder.tool(record_arguments=False, record_result=False)` switches off capture for a sensitive tool.
The call itself is still recorded.

## Behaviour

### Storage

One JSON Lines file per run, named by a random run ID. Each event is written as it happens. The recorder
sets owner-only permissions on every folder it creates and on each file, where the system supports it. It
also writes a `.gitignore` inside `.steadyagent/` so that recordings are not committed by accident.

### Events

`run_start`, `model_start`, `model_end`, `tool_start`, `tool_end`, `run_end`. Each has a schema version, run
ID, sequence number and UTC time. End events also carry a duration from a clock that cannot jump.

Each model or tool call has its own ID, shared by its start and end events, and the ID of the call it ran
inside, if any. This keeps parallel calls apart. The start event is handed to the operating system before
the tool runs, so a killed process still shows what was under way.

A sequence number is used up even when writing its event fails, so a lost event leaves a visible gap.

### Loading

`load_run` returns the run with `complete` set to false, and the reasons listed, when it finds a gap, a
damaged line, no `run_end`, or more than one. A file with no `run_end` has the outcome `interrupted`.

Unknown fields and event types are kept, so Step 4 can add a "blocked" event. The run also lists every place where a value was redacted.
 An unknown major schema version, or a file too damaged to read, raises one
documented error type.

### Tools

- Normal and `async` functions work. The return value and exceptions reach the caller unchanged.
- Arguments are captured before the tool runs, because the tool may change them.
- Capture works on a copy. It never loops over, or calls methods on, objects it does not recognise, because
  that could change what the tool receives.
- Generator functions are refused with a `TypeError` when decorated.

### Outcome

`success`, `failure` or `unknown`, plus where it came from: `reported` by the developer's code, or
`exception`. Leaving the block without `finish` gives `unknown`. An exception gives `failure` with its error
type, and is raised again.

An agent saying it succeeded is not proof. Later judgements go in a separate file linked by run ID. A run
file is never rewritten.

### Model calls

Token counts are optional. A missing count loads as "not recorded", never as zero. Optional counts for
cache reads and writes are included because cached tokens are priced differently. The input count includes
cached tokens, as OpenTelemetry defines it. An exception inside the block is recorded by type and raised again.

### Threads

The current run follows `async` tasks and `asyncio.to_thread`. It does **not** follow ordinary thread pools
by itself. `run.wrap(function)` returns a version that carries the run into another thread.

A tool called with no current run still works, is not recorded, and warns once per tool.

### Values that are not JSON

Stored as a marker holding only the type name, because text versions of objects often contain secrets.
This includes NaN, infinity, tuples and dictionaries with keys that are not text. The loaded run lists every
marker. User data that looks like a marker is escaped, so the two cannot be confused.

### Secrets

Before anything is written:

1. Values under a sensitive name are replaced, at any depth, including inside text that is itself JSON and
   in name-and-value pairs such as HTTP headers.
2. A value caught this way, if it is at least 8 characters long, is also replaced wherever else it appears
   later in the same run.
3. The developer's own cleaning function runs, if there is one, on a copy. If it fails, a marker is
   written, never the original value.

Exception **messages are not stored**, only the error type, because they often repeat inputs.

This does not catch: a secret with an ordinary name, one returned as plain text and never seen under a
sensitive name, or one written before it was first caught. The documentation says so next to the first
example, and points to the per-tool switches.

### When the recorder itself fails

A full disk, a bad path or an internal error never stops the agent or changes its result. The user is
warned once and the run loads as incomplete where possible. This includes the warning itself: it must not
raise even when Python is set to turn warnings into errors.

## Field names

These follow the
[OpenTelemetry generative-AI conventions](https://github.com/open-telemetry/semantic-conventions-genai/tree/b0f9a325d386ea015f91477c3262219721273489),
which are still marked "Development". Names were checked at that commit on 2026-12-22. We copy names only,
and claim no compatibility.

| Ours | OpenTelemetry name |
|---|---|
| Tool name | `gen_ai.tool.name` |
| Tool call ID | `gen_ai.tool.call.id` |
| Tool arguments | `gen_ai.tool.call.arguments` |
| Tool result | `gen_ai.tool.call.result` |
| Model asked for, model that answered | `gen_ai.request.model`, `gen_ai.response.model` |
| Tokens in, out | `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` |
| Cached tokens read, written | `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens` |
| Error type | `error.type` |

Everything else, such as task and outcome, uses a `steadyagent.` prefix.

## Demo agent

A customer-refund agent in `examples/` with invented customers and a scripted fake model: free,
offline and the same every time. It shows one success, one failed tool and one wrong decision.

## Acceptance criteria

1. Generated JSON values with no sensitive names reload equal to the original. Values that look like
   markers are included.
2. Values that are not JSON load as markers, and the run lists each one.
3. Normal and `async` tools return the same values and raise the same exceptions with and without the
   recorder, and receive arguments the recorder has not changed. Generator functions are refused.
4. A failing tool is recorded with its error type and without its message.
5. Fake secrets never appear in the raw file bytes when planted under sensitive names in arguments, nested
   data, JSON text, header pairs, results, model input, task, run input and output, and metadata; when repeated later in the run;
   or when the cleaning function fails.
6. Killing the process at many random points, including mid-write, always leaves a file that loads as
   `interrupted` and incomplete, or as a finished run. It never loads as a false success. If a model or
   tool call was under way, the loaded run names it.
7. Dropping, damaging or duplicating any single event makes the run load as incomplete.
8. With at least 8 threads and 8 `async` tasks, repeated 100 times, events never mix between runs,
   parallel calls inside one run pair up correctly, and wrapped threads are all recorded.
9. With an unwritable folder, a full disk (simulated) and warnings turned into errors, the demo agent
   gives the same result as without the recorder.
10. Each outcome is stored with its source: reported success, reported failure, exception, and no `finish`.
11. A tool called outside a run works and warns once. Missing token counts load as "not recorded".
12. New folders and files are owner-only on Linux and macOS, and `git add -A` in a test repository does not
    stage recordings.
13. The test suite passes with network sockets blocked.
14. Added time per tool call is reported as median and 95th percentile, with call count, payload size and
    machine, against the same tool undecorated. No speed claim is made before this exists.

## What the review of draft 1 changed

- Model calls were logged only afterwards, so a crash during one left no trace.
- Threads, warnings-as-errors, lost events and accidental commits were gaps, shown with small scripts.
- Draft 1 promised to catch secrets in exception messages, which name matching cannot do.
- Grouping repeats by free text was unsafe, so `task_id` was added. In a simulation with one invented spread of
  task difficulty (20 tasks, 10 runs each), a "95%" interval that ignored tasks was right 69% of the time.
- Prices, scores, judge labels, trial numbers and nested runs were considered and left for later steps.

## Not yet decided or checked

Windows permissions, symlinked folders, power loss, and several processes writing to one run.
