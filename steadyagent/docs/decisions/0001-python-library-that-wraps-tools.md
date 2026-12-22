# 0001: Python library that wraps the agent's tools

- Date: 2026-12-22
- Status: Accepted by the user on 2026-12-22

## Context

Steps 1 and 4 need to see tool calls, and Step 4 must be able to stop one before it runs.

## Options

| Option | For | Against |
|---|---|---|
| **Wrap tools in a Python library** | Can block. Easy to test. Works with any Python agent | Sees only wrapped tools. Python only |
| Proxy between agent and tools | Any language. Can block | Harder to set up and debug |
| Read existing logs | Easiest to add | Cannot block; sees actions afterwards |

## Decision

Wrap tools in a Python library with no runtime dependencies.

## Consequences

- An unwrapped tool is invisible and unguarded. Documentation must say so plainly.
- Wrapping is not a sandbox. Code that means to get around the wrapper can. Step 4 must not
  claim otherwise.
