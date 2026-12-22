# steadyagent

> Working name. Status: **planning**. Nothing here is usable yet.

A Python library for developers who build AI agents. It records what an agent does, then uses
that one record to test reliability, check the tests themselves, block risky actions, notice
quality drops and report cost per successful task.

## Where to look

| File | What it is for |
|---|---|
| [RULEBOOK.md](RULEBOOK.md) | The rules, the team and the recipe every step follows |
| [docs/roadmap.md](docs/roadmap.md) | The six steps and what "done" means for each |
| [docs/specs/](docs/specs/) | One design per step, approved before any code |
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
