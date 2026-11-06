"""Negative tests for `scripts/check_third_party_boundaries.py` (ADR-0016).

Each test plants a module in a temporary source tree and asserts that the
checker flags it, or allows it where the boundary permits it.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_third_party_boundaries.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_third_party_boundaries", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


checker = _load()


def plant(root: Path, rel: str, source: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    return path


@pytest.fixture
def src(tmp_path: Path) -> Path:
    root = tmp_path / "src" / "soccer_quant"
    root.mkdir(parents=True)
    return root


def reasons(src: Path) -> list[str]:
    return [v.reason for v in checker.violations(src)]


class TestAllowed:
    def test_real_repository_is_clean(self) -> None:
        assert checker.main() == 0

    @pytest.mark.parametrize(
        ("rel", "source"),
        [
            ("integrations/nautilus/x.py", "from nautilus_trader.model.identifiers import Venue\n"),
            (
                "integrations/nautilus/y.py",
                "from nautilus_trader.backtest.engine import BacktestEngine\n",
            ),
            ("integrations/sportsbet/x.py", "from sportsbet.evaluation import backtest\n"),
            ("integrations/sportsbet/y.py", "import sportsbet.dataloaders\n"),
            ("arbforge/z.py", "import json\nfrom soccer_quant.integrations import nautilus\n"),
        ],
    )
    def test_inside_boundary(self, src: Path, rel: str, source: str) -> None:
        plant(src, rel, source)
        assert reasons(src) == []


class TestBanned:
    @pytest.mark.parametrize(
        ("rel", "source", "expected"),
        [
            # Location rules.
            (
                "arbforge/a.py",
                "import nautilus_trader\n",
                "only allowed under integrations/nautilus/",
            ),
            (
                "arbforge/b.py",
                "from sportsbet.evaluation import backtest\n",
                "only allowed under integrations/sportsbet/",
            ),
            # Banned submodules, even inside the allowed package.
            (
                "integrations/nautilus/c.py",
                "from nautilus_trader.adapters.betfair.factories import X\n",
                "banned",
            ),
            ("integrations/nautilus/d.py", "from nautilus_trader import live\n", "banned"),
            ("integrations/nautilus/e.py", "import nautilus_trader.live.node\n", "banned"),
            (
                "integrations/sportsbet/f.py",
                "from sportsbet.execution import BrowserSession\n",
                "banned",
            ),
            ("integrations/sportsbet/g.py", "from sportsbet import execution\n", "banned"),
            ("integrations/sportsbet/h.py", "import sportsbet.mcp\n", "banned"),
            ("integrations/sportsbet/i.py", "from sportsbet.cli import main\n", "banned"),
            # Dynamic imports with a literal name.
            (
                "integrations/sportsbet/j.py",
                "import importlib\nimportlib.import_module('sportsbet.execution')\n",
                "banned",
            ),
            (
                "integrations/nautilus/k.py",
                "__import__('nautilus_trader.adapters.betfair')\n",
                "banned",
            ),
            # Never importable.
            (
                "arbforge/l.py",
                "from WagerBrain.bankroll import basic_kelly_criterion\n",
                "must not be imported",
            ),
        ],
    )
    def test_violation_is_flagged(self, src: Path, rel: str, source: str, expected: str) -> None:
        plant(src, rel, source)
        found = reasons(src)
        assert found, f"{rel} should have been flagged"
        assert any(expected in r for r in found)

    def test_tests_and_scripts_checked_for_banned_only(self, src: Path, tmp_path: Path) -> None:
        tests = tmp_path / "tests"
        plant(tests, "test_ok.py", "from nautilus_trader.model.identifiers import Venue\n")
        assert checker.violations(src, (tests,)) == []
        plant(tests, "test_bad.py", "from sportsbet.execution import execute_event\n")
        (v,) = checker.violations(src, (tests,))
        assert v.path.name == "test_bad.py"
        assert "banned" in str(v)

    def test_main_exit_code(self, monkeypatch: pytest.MonkeyPatch, src: Path) -> None:
        plant(src, "arbforge/bad.py", "import sportsbet\n")
        original = checker.violations
        monkeypatch.setattr(checker, "violations", lambda *_a, **_k: original(src))
        assert checker.main() == 1


class TestReviewRound2Evasions:
    """Forms that slipped past the checker before review round 2."""

    @pytest.mark.parametrize(
        "source",
        [
            "from nautilus_trader import live\n",
            "from nautilus_trader import adapters\n",
            "from sportsbet import execution\n",
        ],
    )
    def test_from_import_of_banned_submodule_in_tests(self, src: Path, source: str) -> None:
        tests = src.parent.parent / "tests"
        plant(tests, "test_x.py", source)
        found = checker.violations(src, (tests,))
        assert any("banned everywhere" in v.reason for v in found)

    @pytest.mark.parametrize(
        "source",
        [
            "x = __import__('nautilus_trader', fromlist=['live'])\n",
            "import importlib\nm = importlib.import_module('.live', package='nautilus_trader')\n",
            "from importlib import import_module as im\nim('nautilus_trader.live')\n",
            "import pkgutil\nm = pkgutil.resolve_name('nautilus_trader.live.node:TradingNode')\n",
            "import runpy\nrunpy.run_module('nautilus_trader.live')\n",
            "import nautilus_trader\nx = getattr(nautilus_trader, 'live')\n",
            "import nautilus_trader as nt\nx = nt.adapters.betfair\n",
        ],
    )
    def test_dynamic_and_attribute_forms(self, src: Path, source: str) -> None:
        plant(src, "integrations/nautilus/x.py", source)
        assert any("banned everywhere" in r for r in reasons(src))

    def test_non_literal_dynamic_import_rejected(self, src: Path) -> None:
        plant(
            src,
            "integrations/nautilus/x.py",
            "import importlib\nimportlib.import_module('a' + 'b')\n",
        )
        assert any("can't see" in r for r in reasons(src))

    def test_allowed_attribute_access_still_clean(self, src: Path) -> None:
        plant(
            src,
            "integrations/nautilus/x.py",
            "import nautilus_trader.model as m\nv = m.identifiers.Venue\n",
        )
        assert reasons(src) == []


class TestReviewRound3Evasions:
    @pytest.mark.parametrize(
        "source",
        [
            "exec('import nautilus_trader.live')\n",
            "import importlib\ngetattr(importlib, 'import_module')('sportsbet.execution')\n",
            "import importlib\nim = importlib.import_module\nim('nautilus_trader.live')\n",
            "import builtins\nbuiltins.__dict__['__import__']('nautilus_trader.live')\n",
        ],
    )
    def test_hidden_importers_rejected(self, src: Path, source: str) -> None:
        plant(src, "integrations/nautilus/x.py", source)
        assert any("can't see" in r for r in reasons(src))

    def test_own_method_named_like_a_stdlib_importer_is_fine(self, src: Path) -> None:
        plant(
            src,
            "arbforge/x.py",
            "class R:\n    def resolve_name(self, n): return n\nR().resolve_name(input())\n",
        )
        assert reasons(src) == []
