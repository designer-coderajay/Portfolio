# 0003: Build a small reliability tester for plain Python agents

- Date: 2026-12-23
- Status: Accepted by the user on 2026-12-23

## Context

[Inspect AI](https://inspect.aisi.org.uk/metrics.html) already repeats runs, reports "all k runs succeed" and
intervals, and recovers from crashes. It does more than our Step 2 will. An agent must be written as an Inspect
task to use it. We read its documentation and have not run it. The
[Step 2 spec](../specs/step-2-reliability-tester.md) compares the other tools.

## Options

| Option | For | Against |
|---|---|---|
| Use Inspect AI, with Passk | Most complete, least work | Agent must be rewritten. New dependencies. Step 1 records go unused |
| Statistics over Step 1 files only | Smallest | A run that never started leaves no file and vanishes unseen |
| **Small runner, check and statistics** | Works with a plain Python function. Counts every planned run. Shows claims against checks | Repeats part of what others do. We maintain it |

## Decision

Build the small version. Send anyone who uses Inspect, or needs a sandbox, to Inspect.

The user also decided:

- A crash, a timeout or an unreachable model counts as a failure, with the error type shown.
- Comparing two versions of an agent waits for its own step.
- Runs happen one at a time for now.

## Consequences

- We do not add what Inspect does better, such as sandboxing or resuming, without a new decision.
- Large tests are slow, because nothing runs in parallel.
