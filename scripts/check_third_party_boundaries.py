"""Fail if a third-party betting library escapes its integration boundary.

Rules (ADR-0002, ADR-0016, and CLAUDE.md hard rule 1):

- `nautilus_trader` may be imported only under `integrations/nautilus/`.
  **Nowhere** may import `nautilus_trader.adapters` (Betfair and the other
  venue clients place real orders) or `nautilus_trader.live` (live trading
  nodes). Backtesting and model types only.
- `sportsbet` (the `sports-betting` package) may be imported only under
  `integrations/sportsbet/`. **Nowhere** may import `sportsbet.execution`
  (it drives a real browser to place bets on a sportsbook account),
  `sportsbet.mcp` (it exposes that execution as an agent tool), or
  `sportsbet.cli` (it wraps both).
- `WagerBrain` must never be imported. Its correct formulas were ported
  into `arbforge/oddsmath.py`, and its Kelly function is wrong.

Static `import`/`from` statements are checked, as well as
`importlib.import_module("...")` and `__import__("...")` calls with a literal
module name.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Rule:
    package: str
    allowed_dir: str | None
    """Path relative to `src/soccer_quant` where the package may be imported,
    or None if it may not be imported anywhere."""
    banned_submodules: tuple[str, ...] = ()


RULES: tuple[Rule, ...] = (
    Rule(
        "nautilus_trader",
        "integrations/nautilus",
        ("nautilus_trader.adapters", "nautilus_trader.live"),
    ),
    Rule(
        "sportsbet",
        "integrations/sportsbet",
        ("sportsbet.execution", "sportsbet.mcp", "sportsbet.cli"),
    ),
    Rule("WagerBrain", None),
)


@dataclass(frozen=True, slots=True)
class Violation:
    path: Path
    line: int
    module: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.module}: {self.reason}"


def _under(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def imported_modules(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """(line, dotted module) for every import in `tree`, including literal
    dynamic imports. `from a import b` yields both `a` and `a.b`, so that
    `from nautilus_trader import live` is caught."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.lineno, node.module
            for alias in node.names:
                yield node.lineno, f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id if isinstance(func, ast.Name) else None
            )
            first = node.args[0]
            if (
                name in ("import_module", "__import__")
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
            ):
                yield node.lineno, first.value


def check_file(path: Path, source_root: Path) -> list[Violation]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[Violation] = []
    seen: set[tuple[int, str]] = set()
    for line, module in imported_modules(tree):
        for rule in RULES:
            if not _under(module, rule.package) or (line, rule.package) in seen:
                continue
            banned = next((b for b in rule.banned_submodules if _under(module, b)), None)
            if banned:
                found.append(Violation(path, line, module, f"{banned} is banned everywhere"))
            elif rule.allowed_dir is None:
                found.append(Violation(path, line, module, f"{rule.package} must not be imported"))
            elif not path.is_relative_to(source_root / rule.allowed_dir):
                found.append(
                    Violation(path, line, module, f"only allowed under {rule.allowed_dir}/")
                )
            else:
                continue
            seen.add((line, rule.package))
    return found


def violations(source_root: Path, extra_roots: tuple[Path, ...] = ()) -> list[Violation]:
    """Check `source_root` (package boundaries apply) and `extra_roots`
    (tests and scripts: banned submodules apply, location rules don't)."""
    out: list[Violation] = []
    for path in sorted(source_root.rglob("*.py")):
        out.extend(check_file(path, source_root))
    for root in extra_roots:
        for path in sorted(root.rglob("*.py")):
            out.extend(
                v
                for v in check_file(path, source_root)
                if "banned" in v.reason or "must not be imported" in v.reason
            )
    return out


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    offenders = violations(repo / "src" / "soccer_quant", (repo / "tests", repo / "scripts"))
    for v in offenders:
        print(v, file=sys.stderr)
    return 1 if offenders else 0


if __name__ == "__main__":
    raise SystemExit(main())
