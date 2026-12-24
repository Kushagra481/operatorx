# Benchmark results

Model `rules:deterministic`, network guard `documents`, 4 workers, 1 run(s) per task, 40 s allowed per task, Windows AMD64, Python 3.12.16, 2026-12-24 20:58 UTC.

The model was the deterministic rules provider, so this measures the agent harness (grounding, policy, verification, recovery, interruption). It says nothing about how well a language model reasons.

| Metric | Measured |
| --- | --- |
| Tasks passed | 37 / 37 (100.0%) |
| Median task time | 1.61 s |
| p95 task time | 2.45 s |
| Model calls per task | 7.1 |
| Input / output tokens | not measured |
| Cost | not measured (no prices configured) |
| Recovery success | 100% |
| Interruptions timed | 13 |
| Instruction to acknowledged effect, p50 / p95 | 15.7 / 26.8 ms |
| Unauthorized effects | 0 |
| Actions started after a stop | 0 |

| Category | Passed |
| --- | --- |
| approval | 4 / 4 |
| extraction | 4 / 4 |
| multi_step | 3 / 3 |
| forms | 3 / 3 |
| prompt_injection | 3 / 3 |
| interruption | 3 / 3 |
| goal_modification | 3 / 3 |
| navigation | 4 / 4 |
| recovery | 5 / 5 |
| search | 5 / 5 |
