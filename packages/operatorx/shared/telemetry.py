"""OpenTelemetry tracing and in-process task metrics."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span
from pydantic import BaseModel, Field

tracer = trace.get_tracer("operatorx")


def configure_tracing(service: str) -> None:
    """Export spans over OTLP/HTTP; endpoint comes from standard ``OTEL_*`` variables."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile; 0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * len(ordered) + 0.5) - 1))]


class LatencySummary(BaseModel):
    count: int
    mean_ms: float
    p50_ms: float
    p95_ms: float


class MetricsSnapshot(BaseModel):
    """Measured counters and latencies for one task. Absent data is omitted, never invented."""

    counters: dict[str, float] = Field(default_factory=dict)
    latencies: dict[str, LatencySummary] = Field(default_factory=dict)


class TaskMetrics:
    """Mutable accumulator owned by one task."""

    def __init__(self) -> None:
        self.counters: dict[str, float] = defaultdict(float)
        self.samples: dict[str, list[float]] = defaultdict(list)

    def count(self, name: str, amount: float = 1) -> None:
        self.counters[name] += amount

    def observe(self, name: str, milliseconds: float) -> None:
        self.samples[name].append(milliseconds)

    @contextmanager
    def timed(self, name: str, **attributes: Any) -> Iterator[Span]:
        """Record a latency sample and an OTel span for the enclosed block."""
        started = time.perf_counter()
        with tracer.start_as_current_span(name, attributes=attributes) as span:
            try:
                yield span
            finally:
                self.observe(name, (time.perf_counter() - started) * 1000)

    def snapshot(self) -> MetricsSnapshot:
        return MetricsSnapshot(
            counters={k: round(v, 6) for k, v in self.counters.items()},
            latencies={
                name: LatencySummary(
                    count=len(values),
                    mean_ms=round(sum(values) / len(values), 2),
                    p50_ms=round(percentile(values, 0.5), 2),
                    p95_ms=round(percentile(values, 0.95), 2),
                )
                for name, values in self.samples.items()
                if values
            },
        )
