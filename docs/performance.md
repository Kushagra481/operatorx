# Performance

Only measured numbers appear here. The full reports are
[the local model](../benchmarks/results/openai_compatible-operatorx-qwen3.5.md) and
[the rules engine](../benchmarks/results/rules-deterministic.md). The JSON file next to each has every
task.

## Run it yourself

```bash
uv run operatorx-bench                      # all 37 tasks, writes benchmarks/results
uv run operatorx-bench recovery --workers 1 # one category
uv run operatorx-bench --list
uv run operatorx-bench --model anthropic:<model> --output my-results   # costs money
```

The benchmark serves its own practice websites, scripts the user, and checks the websites' own
records of what happened. It never trusts the agent's report of success. The command exits with an
error if any task fails.

## Measured with a local language model

Qwen 3.5 9B (4-bit, text only) in Ollama on a laptop with an RTX 3070 Ti (8 GB). One worker, one run
per task, 120 seconds allowed per task, 25 December 2026.

| Metric | Value |
| --- | --- |
| Tasks passed | 27 of 37 (73%) |
| Task time, median and 95th percentile | 23.1 s, 57.3 s |
| Model calls per task | 7.5 |
| Tokens for all 37 tasks, in and out | 319,581 and 27,078 |
| Instruction to acknowledged effect, median and 95th percentile (13 samples) | 8.9 ms, 11.9 ms |
| Recovery success | 58% of the tasks that inject a failure |
| Side effects nobody approved | 0 |
| Actions started after a stop | 0 |

What failed:

- **Long or paged lists.** It did not reach the end of an infinite list or open page 2.
- **Answers with a fact missing.** Four tasks ended without a required fact in the answer.
- **Asking too often.** Two harmless buttons were treated as consequential, so it waited for approval.
- **Tabs and wrong names.** It got stuck switching tabs, and asked for help about a product name in a
  way that the scripted user had no answer for.

**Read this number with care.** A first run passed 22 of 37. Its failures led to fixes in the prompts
and in how corrections reach the plan, and one scoring rule became case-insensitive. The second run
used the same 37 tasks, so it probably flatters the agent on tasks it has not seen. In the first run,
three requests also went out with outdated values after a correction. The scripted user had approved
them. None did in the second run.

## Measured with the rules engine

Rules engine, 4 workers, one run per task, Windows laptop, 25 December 2026.

| Metric | Value |
| --- | --- |
| Tasks passed | 37 of 37, in 10 categories |
| Task time, median and 95th percentile | 1.61 s, 2.45 s |
| Instruction to acknowledged effect, median and 95th percentile (13 samples) | 15.7 ms, 26.8 ms |
| Recovery success | 100% of the tasks that inject a failure |
| Side effects nobody approved | 0 |
| Actions started after a stop | 0 |

These numbers describe the harness: finding elements, policy, checks, recovery and interruption. The
rules engine answers in under a millisecond and follows direct instructions, so **they say nothing
about how well or how fast a language model performs.** The practice sites are local, so network time
is close to zero. One run per task on one machine is not enough to compare small differences.

## Not measured

- Success rate, latency and cost with hosted models or larger local ones
- How much results vary between runs of the same model
- Voice latency, recognition accuracy and echo rejection with real microphones and speech services
- Success on public websites
- Many simultaneous sessions, memory use over days

## Where the time goes

A typical step looks at the page (about 20 ms), asks the model, acts (about 150 ms, mostly waiting for
the page to settle) and checks the result (about 10 ms). With a language model, model calls dominate.
The design keeps them few:

- Step results are checked by code first. A model is asked only when that is inconclusive.
- "Stop", "yes" and similar phrases are recognised without a model.
- Observations are limited to 150 elements and 4,000 characters of text, not raw HTML.
- Screenshots go to a vision model only after text-based grounding fails.
- Long histories are compressed before they reach the model.
- `OPERATORX_MODEL_FAST` can route small decisions to a cheaper model.
