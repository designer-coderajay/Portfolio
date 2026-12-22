# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/). Versions: [SemVer](https://semver.org/).

## Unreleased

- Project structure, rule book, agent team and Step 1 design draft.
- Recorder: `Recorder`, `@recorder.tool`, `recorder.run`, `run.model_call`, `run.wrap` and `load_run`.
  Runs are stored as JSON Lines, and missing or damaged events are reported on loading.
- Values under sensitive names, and later copies of them in the same run, are hidden before writing.
- Demo refund agent in `examples/`, and a benchmark of the time recording adds.
- Exceptions raised by the agent's own signal handlers pass through the recorder unchanged. A run in which
  one interrupted the recording loads as incomplete, and later runs are not affected.
- `NAME=value` lines are hidden to the end of the line, and private key blocks wherever they appear.
