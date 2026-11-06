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

Static `import`/`from` statements are checked, as well as dynamic imports
(`importlib.import_module`, `__import__` including `fromlist`,
`pkgutil.resolve_name`, `runpy.run_module`, under any alias) and attribute
access on an imported module (`nt.live`, `getattr(nt, "live")`). A dynamic
import whose name isn't a string literal can't be checked and is rejected.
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


DYNAMIC_IMPORTERS = frozenset(
    {"import_module", "__import__", "resolve_name", "run_module", "find_spec", "_gcd_import"}
)
UNCHECKABLE = "<non-literal>"
"""Pseudo-module for a dynamic import whose name isn't a string literal."""


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _call_name(func: ast.expr, aliases: dict[str, str]) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        target = aliases.get(func.id, func.id)
        return target.rsplit(".", 1)[-1]
    return None


def _dotted(node: ast.expr, aliases: dict[str, str]) -> str | None:
    """`nt.live.node` -> `nautilus_trader.live.node` when `nt` is an imported
    module alias; `getattr(nt, "live")` likewise."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id)
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value, aliases)
        return f"{base}.{node.attr}" if base else None
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
    ):
        base = _dotted(node.args[0], aliases)
        attr = _literal(node.args[1])
        if base and attr:
            return f"{base}.{attr}"
    return None


def _dynamic(call: ast.Call, name: str) -> Iterator[str]:
    first = call.args[0] if call.args else _keyword(call, "name")
    target = _literal(first)
    if target is None:
        yield UNCHECKABLE
        return
    target = target.split(":", 1)[0]  # pkgutil.resolve_name("pkg.mod:attr")
    package = _literal(_keyword(call, "package"))
    if target.startswith("."):
        if package is None:
            yield UNCHECKABLE
            return
        target = package + target if target != "." else package
    yield target
    if name == "__import__":
        fromlist = call.args[3] if len(call.args) > 3 else _keyword(call, "fromlist")
        if isinstance(fromlist, ast.List | ast.Tuple | ast.Set):
            for elt in fromlist.elts:
                sub = _literal(elt)
                yield f"{target}.{sub}" if sub else UNCHECKABLE
        elif fromlist is not None:
            yield UNCHECKABLE


def imported_modules(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """(line, dotted module) for every import in `tree`, including dynamic
    imports (`importlib.import_module`, `__import__` with `fromlist`,
    `pkgutil.resolve_name`, `runpy.run_module`, under any alias) and attribute
    access on an imported module (`nt.live`, `getattr(nt, "live")`).
    `from a import b` yields both `a` and `a.b`. A dynamic import with a
    non-literal name yields `UNCHECKABLE`."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
                else:
                    head = alias.name.split(".", 1)[0]
                    aliases[head] = head
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.lineno, node.module
            for alias in node.names:
                yield node.lineno, f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Call):
            name = _call_name(node.func, aliases)
            if name in DYNAMIC_IMPORTERS:
                for target in _dynamic(node, name):
                    yield node.lineno, target
            dotted = _dotted(node, aliases)
            if dotted:
                yield node.lineno, dotted
        elif isinstance(node, ast.Attribute):
            dotted = _dotted(node, aliases)
            if dotted:
                yield node.lineno, dotted


def check_file(path: Path, source_root: Path) -> list[Violation]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[Violation] = []
    seen: set[tuple[int, str, str]] = set()

    def add(line: int, module: str, reason: str) -> None:
        if (line, module, reason) not in seen:
            seen.add((line, module, reason))
            found.append(Violation(path, line, module, reason))

    placed: set[tuple[int, str]] = set()
    for line, module in imported_modules(tree):
        if module == UNCHECKABLE:
            add(line, module, "dynamic import with a non-literal name can't be checked: banned")
            continue
        for rule in RULES:
            if not _under(module, rule.package):
                continue
            # Banned submodules are checked for every name, never deduped away
            # by an earlier location violation on the same line.
            banned = next((b for b in rule.banned_submodules if _under(module, b)), None)
            if banned:
                add(line, banned, f"{banned} is banned everywhere")
                continue
            if (line, rule.package) in placed:
                continue
            if rule.allowed_dir is None:
                add(line, rule.package, f"{rule.package} must not be imported")
            elif not path.is_relative_to(source_root / rule.allowed_dir):
                add(line, rule.package, f"only allowed under {rule.allowed_dir}/")
            else:
                continue
            placed.add((line, rule.package))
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
