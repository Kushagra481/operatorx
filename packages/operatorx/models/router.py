"""Routes calls by role and enforces per-task budgets, timeouts, and accounting."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel

from operatorx.models.base import ModelError, ModelProvider, ModelRequest, ModelRole
from operatorx.shared.errors import BudgetExceeded
from operatorx.shared.telemetry import TaskMetrics


@dataclass(frozen=True, slots=True)
class Route:
    provider: ModelProvider
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider.name}:{self.model}"


def parse_prices(spec: str) -> dict[str, tuple[float, float]]:
    """Parse ``provider:model=input/output`` pairs in USD per million tokens."""
    prices: dict[str, tuple[float, float]] = {}
    for item in filter(None, (part.strip() for part in spec.split(","))):
        label, _, amounts = item.rpartition("=")
        input_price, _, output_price = amounts.partition("/")
        prices[label] = (float(input_price), float(output_price))
    return prices


class ModelRouter:
    """Per-task facade over the configured providers."""

    def __init__(
        self,
        routes: Mapping[ModelRole, Route],
        metrics: TaskMetrics,
        *,
        max_calls: int = 120,
        timeout_s: float = 90.0,
        prices: Mapping[str, tuple[float, float]] | None = None,
    ) -> None:
        self._routes = routes
        self._metrics = metrics
        self._max_calls = max_calls
        self._timeout = timeout_s
        self._prices = prices or {}
        self.calls = 0

    def label(self, role: ModelRole) -> str:
        return self._routes[role].label

    async def generate[T: BaseModel](self, request: ModelRequest[T]) -> T:
        """Call the role's model. Raises ModelError or BudgetExceeded, never returns bad output."""
        if self.calls >= self._max_calls:
            raise BudgetExceeded(f"model-call budget of {self._max_calls} exhausted")
        self.calls += 1
        route = self._routes[request.role]
        self._metrics.count("model_calls")
        with self._metrics.timed("model", role=request.role, model=route.label):
            try:
                async with asyncio.timeout(self._timeout):
                    result = await route.provider.generate(route.model, request)
            except TimeoutError as exc:
                self._metrics.count("model_errors")
                raise ModelError(f"{route.label} timed out after {self._timeout:.0f}s") from exc
            except ModelError:
                self._metrics.count("model_errors")
                raise
        usage = result.usage
        self._metrics.count("input_tokens", usage.input_tokens)
        self._metrics.count("output_tokens", usage.output_tokens)
        self._metrics.count("cached_tokens", usage.cached_tokens)
        # Cost is reported only when the operator supplied prices; it is never guessed.
        if price := self._prices.get(route.label):
            cost = usage.input_tokens * price[0] + usage.output_tokens * price[1]
            self._metrics.count("cost_usd", cost / 1_000_000)
        return result.value
