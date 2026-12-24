"""Command line entry point: ``operatorx-bench [filter ...]``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from operatorx.browser import BrowserPool
from operatorx.models import ModelRole
from operatorx.runtime.providers import build_routes, close_routes
from operatorx.shared.config import Settings

from operatorx_bench.report import Report, summarise, to_markdown, write_report
from operatorx_bench.runner import TASK_TIMEOUT_S, TaskResult, run_task
from operatorx_bench.sites import running_site
from operatorx_bench.tasks import TASKS, BenchTask


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the OperatorX benchmark on local test sites.")
    parser.add_argument(
        "filters", nargs="*", help="run only task ids or categories containing these"
    )
    parser.add_argument("--model", default="rules:deterministic", help="provider:model")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--repeat", type=int, default=1, help="runs per task")
    parser.add_argument(
        "--timeout", type=float, default=TASK_TIMEOUT_S, help="seconds allowed per task"
    )
    parser.add_argument("--guard", choices=["documents", "strict"], default="documents")
    parser.add_argument("--output", type=Path, default=Path("benchmarks/results"))
    parser.add_argument("--list", action="store_true", help="list tasks and exit")
    return parser.parse_args()


def _selected(filters: list[str]) -> list[BenchTask]:
    return [t for t in TASKS if not filters or any(f in t.id or f in t.category for f in filters)]


async def _run(args: argparse.Namespace, tasks: list[BenchTask]) -> Report:
    routes = build_routes(Settings(model_default=args.model))
    route = routes[ModelRole.PLANNER]
    pool = BrowserPool()
    waiting = [task for _ in range(args.repeat) for task in tasks]
    results: list[TaskResult] = []

    async def worker() -> None:
        async with running_site() as site:
            while waiting:
                result = await run_task(
                    waiting.pop(0),
                    site,
                    pool,
                    provider=route.provider,
                    model=route.model,
                    guard=args.guard,
                    timeout_s=args.timeout,
                )
                results.append(result)
                mark = "ok  " if result.success else "FAIL"
                print(f"{mark} {result.task_id:28} {result.duration_s:6.2f}s", flush=True)
                for problem in result.problems:
                    print(f"       {problem}")

    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(min(args.workers, len(waiting))):
                group.create_task(worker())
    finally:
        await pool.close()
        await close_routes(routes)
    results.sort(key=lambda r: r.task_id)
    return Report(
        model=args.model,
        network_guard=args.guard,
        workers=args.workers,
        repeat=args.repeat,
        timeout_s=args.timeout,
        summary=summarise(results),
        results=results,
    )


def main() -> None:
    args = _arguments()
    tasks = _selected(args.filters)
    if args.list or not tasks:
        print("\n".join(f"{t.category:18} {t.id}" for t in tasks) or "no task matches")
        sys.exit(0 if tasks else 2)
    report = asyncio.run(_run(args, tasks))
    print(to_markdown(report))
    if not args.filters:
        print(f"Saved to {write_report(report, args.output)}")
    sys.exit(0 if report.summary.passed == report.summary.tasks else 1)


if __name__ == "__main__":
    main()
