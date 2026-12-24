"""Keeps the dependency direction honest: lower layers never import higher ones."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PACKAGE = ROOT / "packages" / "operatorx"
ALLOWED = {
    "shared": set(),
    "events": {"shared"},
    "models": {"shared"},
    "browser": {"shared"},
    "voice": {"shared"},
    "agent": {"shared", "events", "models", "browser"},
    "runtime": {"shared", "events", "models", "browser", "voice", "agent"},
    "storage": {"shared", "events", "agent", "runtime"},
    "memory": {"shared", "agent", "storage"},
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    return names | {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}


@pytest.mark.parametrize("layer", ALLOWED)
def test_layer_imports_only_lower_layers(layer: str) -> None:
    for path in (PACKAGE / layer).rglob("*.py"):
        used = {m.split(".")[1] for m in _imports(path) if m.startswith("operatorx.")}
        assert used <= ALLOWED[layer] | {layer}, path
        assert not any(m.startswith(("operatorx_api", "operatorx_bench")) for m in _imports(path))


def test_every_layer_is_covered() -> None:
    assert {p.name for p in PACKAGE.iterdir() if (p / "__init__.py").exists()} == set(ALLOWED)


def test_only_the_browser_layer_runs_scripts_in_a_page() -> None:
    for path in [*(ROOT / "packages").rglob("*.py"), *(ROOT / "apps" / "api").rglob("*.py")]:
        if "browser" in path.relative_to(ROOT).parts[:3] or path.parent.name == "browser":
            continue
        assert ".evaluate(" not in path.read_text(encoding="utf-8").replace(
            "policy.evaluate(", ""
        ), path
