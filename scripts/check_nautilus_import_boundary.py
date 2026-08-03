"""Fail if ``nautilus_trader`` escapes the integration boundary (ADR-0002)."""

from __future__ import annotations

import ast
from pathlib import Path


def _imports_nautilus(module: ast.Module) -> bool:
    """Whether `module` imports NautilusTrader at any level."""
    for node in ast.walk(module):
        if isinstance(node, ast.Import) and any(
            alias.name == "nautilus_trader" or alias.name.startswith("nautilus_trader.")
            for alias in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (node.module == "nautilus_trader" or node.module.startswith("nautilus_trader."))
        ):
            return True
    return False


def violations(source_root: Path) -> list[Path]:
    """Nautilus-importing modules located outside `integrations/nautilus`."""
    boundary = source_root / "integrations" / "nautilus"
    return [
        path
        for path in source_root.rglob("*.py")
        if not path.is_relative_to(boundary)
        and _imports_nautilus(ast.parse(path.read_text(), filename=path))
    ]


def main() -> int:
    """Print violations and return a CI-friendly status code."""
    source_root = Path(__file__).resolve().parents[1] / "src" / "soccer_quant"
    offenders = violations(source_root)
    if not offenders:
        return 0
    for path in offenders:
        print(f"nautilus_trader import outside integrations/nautilus: {path}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
