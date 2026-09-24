"""Dependency direction: inner layers never import outer ones or provider/framework code."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src" / "vagent"
FRAMEWORKS = ("fastapi", "starlette", "uvicorn", "httpx2")

FORBIDDEN = {
    "domain": (
        "vagent.application",
        "vagent.adapters",
        "vagent.observability",
        "vagent.config",
        "vagent.bootstrap",
        *FRAMEWORKS,
    ),
    "application": ("vagent.adapters", "vagent.config", "vagent.bootstrap", *FRAMEWORKS),
    "observability": ("vagent.application", "vagent.adapters", *FRAMEWORKS),
    "adapters/outbound": ("vagent.adapters.inbound", "fastapi", "starlette"),
}


def imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("layer", FORBIDDEN)
def test_layer_imports_point_inward(layer: str) -> None:
    files = list((SRC / layer).rglob("*.py"))
    violations = [
        f"{path.relative_to(SRC)} imports {name}"
        for path in files
        for name in imports(path)
        if name.startswith(FORBIDDEN[layer])
    ]

    assert files, f"no files in {layer}"
    assert not violations, "\n".join(violations)
