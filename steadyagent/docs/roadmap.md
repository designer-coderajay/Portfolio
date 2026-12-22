# Roadmap

Exact thresholds are set in each step's own spec, before its experiments run.

One step at a time. A step starts only when the previous one is done and the user has approved
the new step's spec.

| Step | Build | Reduces | Done when | Status |
|---|---|---|---|---|
| 1 | Recorder and demo agent | Foundation for all | A run reloads with nothing missing unless reported, failures are recorded, and secrets under sensitive names never reach disk | Built and reviewed, waiting for acceptance |
| 2 | Reliability tester | Agents that pass once and fail later | On simulated agents with a known success rate, the intervals contain the true rate as often as they claim, including tasks of unequal difficulty and small samples. Unknown and interrupted runs are counted, never dropped | Not started |
| 3 | Test checker | Benchmarks that can be gamed | Broken tests are caught and healthy ones are not flagged, with both rates reported. AI-judge errors against human labels are reported in each direction, with intervals | Not started |
| 4 | Permission guard | Unsafe actions, excess access | A fixed attack-and-accident suite is blocked, with false blocks reported alongside | Not started |
| 5 | Quality alarm | Hidden quality drops | Planted drops of a stated size are detected within a stated delay, at a stated false-alarm rate per monitoring period. A changed mix of tasks is not mistaken for a drop | Not started |
| 6 | Cost report | Unclear cost and value | Cost of **all** runs divided by successes matches a hand-calculated example with failures, missing token counts and caching. With no successes it says so instead of giving a number | Not started |

## What this project will not claim

- That any of these problems is solved. Each step reduces one, by an amount we measure.
- That each part is new. [Inspect AI](https://inspect.aisi.org.uk/metrics.html) already scores repeated
  runs and has [tool approval](https://inspect.aisi.org.uk/approval.html). Small guard packages such as
  [tool-call-guard](https://pypi.org/project/tool-call-guard/) exist. (Search excerpts read 2026-12-22.)
  [Stepfork](https://github.com/utsab345/stepfork) is close to our recorder and already turns recorded
  failures into tests. See [decision 0002](decisions/0002-build-our-own-recorder.md).
- That it fixes poor company data or proves profit. Step 6 measures cost and success only.

## Before the first public release

- Move to its own repository
- Confirm the name (free on PyPI and npm when checked on 2026-12-22; no trademark check done)
- Confirm the licence
- Decide whether the source package should include the agent and rule files
- Set up private vulnerability reporting
