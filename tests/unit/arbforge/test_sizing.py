from __future__ import annotations

import random
from decimal import Decimal

import pytest

from soccer_quant.arbforge.config import ArbForgeSettings
from soccer_quant.arbforge.sizing import apply_fixture_cap, floor_to_step, size_arb, size_ev_bet
from soccer_quant.pricing.expected_value import ExpectedValue

S = ArbForgeSettings()


def ev(p: float, price: str) -> ExpectedValue:
    d = Decimal(price)
    return ExpectedValue(
        model_probability=p,
        market_probability=p,
        price=d,
        expected_value=p * float(d) - 1.0,
        edge=0.0,
    )


class TestFloorToStep:
    @pytest.mark.parametrize(
        ("amount", "step", "expected"),
        [
            ("2.08", "0.50", "2.00"),
            ("2.50", "0.50", "2.50"),
            ("0.49", "0.50", "0"),
            ("-1", "1", "0"),
        ],
    )
    def test_floor(self, amount: str, step: str, expected: str) -> None:
        assert floor_to_step(Decimal(amount), Decimal(step)) == Decimal(expected)

    def test_step_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            floor_to_step(Decimal("1"), Decimal("0"))


class TestEvSizing:
    def test_skill_worked_example_quarter_kelly(self) -> None:
        d = size_ev_bet(ev(0.50, "2.20"), S)
        assert d.full_kelly_fraction == pytest.approx(0.10 / 1.20)
        assert d.stake == Decimal("2.00")
        assert not d.capped

    def test_skill_worked_example_cap_binds(self) -> None:
        d = size_ev_bet(ev(0.70, "2.00"), S)
        assert d.capped
        assert d.stake == Decimal("5.00")
        assert d.reason == "capped at 5%"

    def test_no_edge_no_stake(self) -> None:
        assert size_ev_bet(ev(0.40, "2.00"), S).stake == 0

    def test_tiny_edge_below_min_bet(self) -> None:
        d = size_ev_bet(ev(0.505, "2.00"), S)
        assert d.stake == 0
        assert "min bet" in d.reason

    def test_invariants_over_random_inputs(self) -> None:
        rng = random.Random(7)
        for _ in range(2000):
            settings = ArbForgeSettings(
                bankroll=Decimal(rng.choice(["50", "100", "137.5", "1000"])),
                stake_step=Decimal(rng.choice(["0.10", "0.50", "1.00"])),
                min_bet=Decimal("1.00"),
            )
            price = Decimal(str(round(rng.uniform(1.05, 15.0), 2)))
            p = rng.uniform(0.01, 0.95)
            d = size_ev_bet(ev(p, str(price)), settings)
            assert 0 <= d.stake <= settings.max_stake
            assert d.stake % settings.stake_step == 0
            assert d.stake == 0 or d.stake >= settings.min_bet
            if p * float(price) - 1 <= 0:
                assert d.stake == 0


class TestArbSizing:
    def test_two_way_arb_hand_computed(self) -> None:
        # 1/2.10 + 1/2.10 = 0.952 -> margin 5%.
        a = size_arb([Decimal("2.10"), Decimal("2.10")], S)
        assert a.implied_sum == pytest.approx(2 / 2.10)
        assert a.theoretical_margin == pytest.approx(0.05)
        # Leg cap $5 binds: equal shares -> outlay 10 -> 5 + 5.
        assert a.stakes == (Decimal("5.00"), Decimal("5.00"))
        assert a.worst_case_profit == Decimal("0.5000")
        assert a.alive

    def test_three_way_arb(self) -> None:
        prices = [Decimal("2.30"), Decimal("4.20"), Decimal("4.00")]
        a = size_arb(prices, S)
        assert a.implied_sum < 1
        assert a.alive
        assert all(s <= S.max_stake for s in a.stakes)
        assert all(s * p - a.outlay > 0 for s, p in zip(a.stakes, prices, strict=True))

    def test_not_an_arb(self) -> None:
        a = size_arb([Decimal("1.90"), Decimal("1.90")], S)
        assert not a.alive
        assert a.reason == "not an arb"

    def test_rounding_kills_a_thin_arb(self) -> None:
        settings = ArbForgeSettings(stake_step=Decimal("1.00"), min_bet=Decimal("1.00"))
        # ~0.2% margin; $1 steps can't preserve it.
        a = size_arb([Decimal("1.50"), Decimal("3.03")], settings)
        assert a.implied_sum < 1
        assert not a.alive
        assert a.reason.startswith("dead after rounding")

    def test_long_shot_leg_below_min_bet(self) -> None:
        a = size_arb([Decimal("1.05"), Decimal("40.0")], S)
        assert a.implied_sum < 1
        assert not a.alive
        assert "min bet" in a.reason

    def test_invalid_prices(self) -> None:
        with pytest.raises(ValueError, match="arb needs"):
            size_arb([Decimal("2.0")], S)

    def test_invariants_over_random_arbs(self) -> None:
        rng = random.Random(11)
        for _ in range(1000):
            n = rng.choice([2, 3])
            probs = [rng.uniform(0.1, 0.8) for _ in range(n)]
            total = sum(probs)
            margin = rng.uniform(0.0, 0.06)
            prices = [Decimal(str(round(1 / (p / total) * (1 + margin), 2))) for p in probs]
            if any(p <= 1 for p in prices):
                continue
            a = size_arb(prices, S)
            assert all(s <= S.max_stake for s in a.stakes)
            assert all(s % S.stake_step == 0 for s in a.stakes)
            if a.alive:
                assert a.worst_case_profit > 0
                assert all(s >= S.min_bet for s in a.stakes)
                assert a.outlay <= Decimal(str(S.arb_max_fraction)) * S.bankroll


class TestFixtureCap:
    def test_shrinks_in_priority_order(self) -> None:
        s = ArbForgeSettings()  # cap = 10% of $100 = $10
        out = apply_fixture_cap(
            [
                ("e1", Decimal("5")),
                ("e1", Decimal("4")),
                ("e1", Decimal("3")),
                ("e2", Decimal("5")),
            ],
            open_exposure={},
            settings=s,
        )
        assert out == [Decimal("5"), Decimal("4"), Decimal("1.00"), Decimal("5")]

    def test_open_exposure_counts_and_min_bet_drops(self) -> None:
        s = ArbForgeSettings()
        out = apply_fixture_cap(
            [("e1", Decimal("5")), ("e1", Decimal("2"))],
            open_exposure={"e1": Decimal("9.50")},
            settings=s,
        )
        assert out == [Decimal("0"), Decimal("0")]  # $0.50 room < $1 min bet

    def test_invariant_random(self) -> None:
        rng = random.Random(4)
        s = ArbForgeSettings()
        for _ in range(500):
            props = [(rng.choice("abc"), Decimal(rng.choice(["1", "2.5", "5"]))) for _ in range(8)]
            out = apply_fixture_cap(props, open_exposure={}, settings=s)
            for ev in "abc":
                assert sum(o for (e, _), o in zip(props, out, strict=True) if e == ev) <= Decimal(
                    "10"
                )
            assert all(o == 0 or o >= s.min_bet for o in out)
