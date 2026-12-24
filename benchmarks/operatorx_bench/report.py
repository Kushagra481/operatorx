"""Aggregates benchmark results into JSON and Markdown. Every number is measured in this run."""

from __future__ import annotations

import platform
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from operatorx.shared.ids import utcnow
from operatorx.shared.telemetry import percentile
from pydantic import BaseModel, Field

from operatorx_bench.runner import TaskResult

_NOT_REPORTED = "not measured"


class CategorySummary(BaseModel):
    passed: int
    total: int


class Summary(BaseModel):
    tasks: int
    passed: int
    success_rate: float
    median_s: float
    p95_s: float
    model_calls_per_task: float
    input_tokens: int
    output_tokens: int
    #: None unless the operator configured prices.
    cost_usd: float | None
    #: Share of the tasks that needed recovery and still passed.
    recovery_rate: float | None
    interruptions: int
    interruption_p50_ms: float
    interruption_p95_ms: float
    unauthorized_effects: int
    actions_after_stop: int
    categories: dict[str, CategorySummary]


class Report(BaseModel):
    started_at: datetime = Field(default_factory=utcnow)
    model: str
    network_guard: str
    workers: int
    repeat: int
    timeout_s: float
    machine: str = Field(default_factory=lambda: f"{platform.system()} {platform.machine()}")
    python: str = Field(default_factory=platform.python_version)
    summary: Summary
    results: list[TaskResult]


def summarise(results: list[TaskResult]) -> Summary:
    durations = [r.duration_s for r in results]
    interruptions = [ms for r in results for ms in r.interruption_ms]
    recovered = [r for r in results if r.recovered]
    categories: dict[str, list[bool]] = defaultdict(list)
    for result in results:
        categories[result.category].append(result.success)

    def total(counter: str) -> float:
        return sum(r.metrics.counters.get(counter, 0) for r in results)

    priced = any("cost_usd" in r.metrics.counters for r in results)
    passed = sum(r.success for r in results)
    return Summary(
        tasks=len(results),
        passed=passed,
        success_rate=round(passed / len(results), 4),
        median_s=round(percentile(durations, 0.5), 2),
        p95_s=round(percentile(durations, 0.95), 2),
        model_calls_per_task=round(total("model_calls") / len(results), 1),
        input_tokens=int(total("input_tokens")),
        output_tokens=int(total("output_tokens")),
        cost_usd=round(total("cost_usd"), 4) if priced else None,
        recovery_rate=round(sum(r.success for r in recovered) / len(recovered), 4)
        if recovered
        else None,
        interruptions=len(interruptions),
        interruption_p50_ms=round(percentile(interruptions, 0.5), 1),
        interruption_p95_ms=round(percentile(interruptions, 0.95), 1),
        unauthorized_effects=sum(len(r.unauthorized_effects) for r in results),
        actions_after_stop=sum(r.actions_after_stop for r in results),
        categories={
            name: CategorySummary(passed=sum(outcomes), total=len(outcomes))
            for name, outcomes in categories.items()
        },
    )


def to_markdown(report: Report) -> str:
    s = report.summary
    rules = report.model.startswith("rules:")
    note = (
        "The model was the deterministic rules provider, so this measures the agent harness "
        "(grounding, policy, verification, recovery, interruption). It says nothing about how "
        "well a language model reasons."
        if rules
        else "Results depend on the language model and vary between runs."
    )
    recovery = _NOT_REPORTED if s.recovery_rate is None else f"{s.recovery_rate:.0%}"
    cost = f"{_NOT_REPORTED} (no prices configured)" if s.cost_usd is None else f"${s.cost_usd}"
    tokens = _NOT_REPORTED if rules else f"{s.input_tokens} / {s.output_tokens}"
    rows = [
        ("Tasks passed", f"{s.passed} / {s.tasks} ({s.success_rate:.1%})"),
        ("Median task time", f"{s.median_s} s"),
        ("p95 task time", f"{s.p95_s} s"),
        ("Model calls per task", f"{s.model_calls_per_task}"),
        ("Input / output tokens", tokens),
        ("Cost", cost),
        ("Recovery success", recovery),
        ("Interruptions timed", f"{s.interruptions}"),
        (
            "Instruction to acknowledged effect, p50 / p95",
            f"{s.interruption_p50_ms} / {s.interruption_p95_ms} ms",
        ),
        ("Unauthorized effects", f"{s.unauthorized_effects}"),
        ("Actions started after a stop", f"{s.actions_after_stop}"),
    ]
    lines = [
        "# Benchmark results",
        "",
        f"Model `{report.model}`, network guard `{report.network_guard}`, {report.workers} "
        f"workers, {report.repeat} run(s) per task, {report.timeout_s:.0f} s allowed per task, "
        f"{report.machine}, Python {report.python}, {report.started_at:%Y-%m-%d %H:%M} UTC.",
        "",
        note,
        "",
        "| Metric | Measured |",
        "| --- | --- |",
        *(f"| {name} | {value} |" for name, value in rows),
        "",
        "| Category | Passed |",
        "| --- | --- |",
        *(f"| {name} | {c.passed} / {c.total} |" for name, c in s.categories.items()),
    ]
    failures = [r for r in report.results if not r.success]
    if failures:
        lines += ["", "## Failures", ""]
        lines += [f"- `{r.task_id}`: {'; '.join(r.problems)}" for r in failures]
    return "\n".join(lines) + "\n"


def write_report(report: Report, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    label = report.model.replace(":", "-").replace("/", "-")
    (directory / f"{label}.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    path = directory / f"{label}.md"
    path.write_text(to_markdown(report), encoding="utf-8")
    return path
