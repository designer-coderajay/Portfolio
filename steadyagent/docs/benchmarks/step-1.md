# Step 1: time added to each tool call

Measured on 2026-12-22 with this command, run from `steadyagent/`:

```bash
uv run python benchmarks/tool_call_overhead.py --processes 10
```

Machine: Intel(R) Xeon(R) Processor @ 2.10GHz, 4 CPUs, Linux-6.18.44-fc-v4990-x86_64-with-glibc2.39
Load average at the start: 0.54, 0.83, 1.62
Python: 3.13.18
Runs: 10 fresh processes for each row

| Payload, in and out | Calls | Undecorated median | Added median (range) | Added p95 (range) |
|---|---|---|---|---|
| 0.1 KB | 1000 | 0.17 µs | 86 µs (80 to 124) | 133 µs (110 to 188) |
| 1.3 KB | 1000 | 0.17 µs | 334 µs (314 to 513) | 534 µs (353 to 593) |
| 13.4 KB | 1000 | 0.24 µs | 2750 µs (2564 to 4423) | 4703 µs (3057 to 4930) |
| 135.1 KB | 200 | 0.50 µs | 28445 µs (26465 to 42663) | 44888 µs (34426 to 47395) |
| 13.4 KB, 10 remembered secrets | 1000 | 0.30 µs | 4623 µs (3542 to 6235) | 6338 µs (5959 to 6681) |

How to read it:

- The tool does nothing. It takes the payload as its argument and returns it, so each call copies,
  checks and writes the payload twice. "Added" is the time of the decorated call minus the time of the
  undecorated call just before it.
- Each process gives one median and one 95th percentile (p95). The table shows the median of the ten
  results, and the lowest and highest of them in brackets.
- The p95 says how much single calls spread within a process. It is not the uncertainty of the median.
  The range in brackets shows how far results differ between processes.
- "10 remembered secrets" means that ten values were caught under a sensitive name earlier in the run, so
  every later text is searched for them.
- The payload is a list of small invented orders. The time depends on the number of values as well as
  their size, so one long text costs less than many small fields of the same total size.
- The code changed a little after this measurement. Old and new code run in turn, ten times each on the
  same machine with a similar payload, differed by at most 9% (fastest median of each, two comparisons).
  That is less than the ranges above, so the table was not measured again.
- The machine was a virtual one, shared with other work we cannot see. In some processes everything
  was more than 1.5 times as slow. Nothing was measured on other machines or compared with other tools.
