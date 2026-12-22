# steadyagent

Read [RULEBOOK.md](RULEBOOK.md) before changing anything here. It wins over agent files and skills;
the user's own instructions win over it.

- `make check` is the only gate. Run it from this folder before saying something works.
- Current step and its status: [docs/roadmap.md](docs/roadmap.md). No feature code without an
  approved spec in `docs/specs/`.
- This is a fresh project. Do not read or reuse the portfolio site around it, or the user's earlier
  work. If you ever rely on either, tell the user at that point and name the source.
- The main session coordinates the five agents in `.claude/agents/`. They do not start other agents.
