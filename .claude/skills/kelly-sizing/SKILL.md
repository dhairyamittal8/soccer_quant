---
name: kelly-sizing
description: Size ArbForge paper bets with 0.25 fractional Kelly, a 5% bankroll cap, stake-step rounding and minimum-bet filtering, plus arb leg sizing. Use when touching src/soccer_quant/arbforge/sizing/, reviewing proposed stakes, or explaining why a flagged bet got a zero stake.
metadata:
  version: "0.1.0"
  author: in-house (ArbForge)
---

# Kelly sizing (ArbForge)

## Formulas

For a single +EV bet with decimal price `d` and estimated win probability `p`:

- Edge per unit staked: `EV = p·d − 1`
- Full Kelly fraction: `f* = EV / (d − 1)`, floored at 0. This is
  `risk.staking.full_kelly_fraction`.
- ArbForge stake: `stake = floor_to_step(min(0.25·f*, 0.05) · bankroll)`.
  Return 0 if `stake < min_bet`.

Reuse `risk.staking.FractionalKelly(0.25)` for the Kelly part. Don't
re-implement it. ArbForge only adds the cap, the rounding, and the
minimum-bet filter.

Use `Decimal` for all money. Round **down** to `stake_step`. Rounding up
would silently exceed the Kelly fraction and the cap.

## Arbitrage legs

For an n-way market with best decimal prices `d_i`, the arb margin is
`S = Σ 1/d_i`, and the market is an arb when `S < 1`.

- The equal-payout stake on leg i for total outlay `T` is `T·(1/d_i)/S`.
  The guaranteed return is `T/S`.
- `T` = min(`arb_max_fraction · bankroll`, the 5% per-bet cap applied to the
  largest leg).
- Round each leg **down** to `stake_step`, then **recompute** the worst-case
  profit `min_i(stake_i·d_i) − Σ stake_i`. If it is ≤ 0, or any leg is below
  `min_bet`, the arb is **dead after rounding**. Report it as such. Don't
  silently drop it.

## Worked example ($100 bankroll)

`p = 0.50` and `d = 2.20` give EV = 0.10 and f* = 0.10 / 1.20 = 0.0833.
Quarter Kelly is 0.0208, about $2.08, which rounds down to $2.00 with a
$0.50 step. That passes a $1 minimum. The cap ($5) doesn't bind.

`p = 0.70` and `d = 2.00` give f* = 0.40. Quarter Kelly is 0.10, which the 5%
cap reduces to $5.00.

## Invariants (property-test these)

1. 0 ≤ stake ≤ 0.05 · bankroll.
2. stake is a multiple of `stake_step`.
3. stake == 0 or stake ≥ `min_bet`.
4. Non-positive EV gives a stake of 0.
5. Arb legs that survive rounding have worst-case profit > 0.

## Drawdown circuit breaker

While the paper bankroll is more than `drawdown_halt_fraction` (0.30) below
its running peak, +EV flags are logged with stake 0 (reason `drawdown halt`).
After `drawdown_halt_days` (14) the peak resets to the current bankroll and
staking resumes. Arbs are unaffected. The backtest replay applies the same
rule (`sizing/breaker.py`), so live and backtest sizing agree.
