# 0002: Build a small recorder, and do not rebuild replay

- Date: 2026-12-22
- Status: Accepted by the user on 2026-12-22

## Context

[Stepfork](https://github.com/utsab345/stepfork) 0.3.0 is close to our Step 1. It has a tool decorator, a
recording block, local JSON Lines files, best-effort redaction, replay, and export of a recorded run to a
pytest test. It is Apache-2.0. Its first PyPI release was on 2026-10-09.

It differs in ways that matter to us. Its
[session code](https://raw.githubusercontent.com/utsab345/stepfork/main/src/stepfork/recorder/session.py)
collects events in memory and saves when the block ends, so a killed process loses the run. It needs three
runtime packages. The architect also reports that a value it cannot store raises an error after the tool has
already run. These points come from reading the code and docs; we have not run it.

[Chronicle](https://github.com/theagentplane/chronicle) also replays incidents as tests, but needs a server.

## Options

| Option | For | Against |
|---|---|---|
| Use Stepfork | Fastest. Replay and test export included | Can lose crashed runs. Can interrupt the agent. Young project we do not control |
| Improve Stepfork | Least duplicated work | Depends on its maintainer agreeing |
| **Build a small recorder** | Survives crashes, never breaks the agent, no dependencies, ready for the guard | We maintain it, and part of it duplicates others |

## Decision

Build only the small recorder. Do not build replay or test export until Stepfork has been tried for that
job. Put most of the effort into steps 2 to 6: measured reliability, checked tests, the guard, quality
alarms and cost.

## Consequences

- "A failure becomes a test" is not our distinguishing idea. Others already have versions of it.
- Our case has to rest on measured results, compared with named tools on the same tasks.
- Look at Stepfork again before each step.
