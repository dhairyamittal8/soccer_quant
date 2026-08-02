# ADR-0004 — Fractional Kelly (25%) as the default staking policy

- Status: Accepted
- Date: 2026-08-02
- Deciders: rohil@ercindia.com

## Context

Kelly sizing maximises the long-run growth rate of a bankroll *given the true
probability of the outcome*. We do not have the true probability. We have a
model estimate of it, carrying estimation error from a small sample (38
matches per team-season), model misspecification, and — in a live setting —
possible data staleness.

Kelly's growth-optimality is asymmetric around the true value: overestimating
edge and overbetting destroys capital far faster than underestimating edge and
underbetting forgoes it. Since our probability estimates are systematically
noisier than the formula assumes, full Kelly against an estimate is
meaningfully more aggressive than full Kelly against truth, and the resulting
drawdowns are severe enough to end a strategy before its edge can be measured.

## Decision

**Default staking policy: fractional Kelly at 25%.**

The staking layer supports a set of policies behind one interface:

| Policy | Notes |
|---|---|
| Fractional Kelly, 25% | **Default.** |
| Fractional Kelly, 50% | Available; for use once edge estimates are validated live. |
| Full Kelly | Available; not recommended as an operating point. Kept because it is the analytic reference every fraction is defined against, and it belongs in backtests as an upper bound. |
| Flat staking | Available. The honest baseline: any Kelly variant that cannot beat flat staking in backtest is not earning its complexity. |
| Custom | Arbitrary user-supplied policies implementing the same interface. |

The Kelly fraction is **configuration, not code** — tuning it must never
require a redeploy — and the resolved value is recorded on every run, so any
historical stake is reproducible.

Two properties are non-negotiable regardless of policy:

- **Staking proposes; risk disposes.** A policy returns a *proposed* stake.
  The risk layer independently caps or vetoes it. No policy — including a
  custom one — can size its own way past a risk limit.
- **A staking policy is a pure function of (edge, odds, bankroll state,
  parameters).** No I/O, no engine dependency, no venue awareness. This is
  what makes staking exhaustively testable with property-based tests, which is
  the only practical way to gain confidence in code whose bugs are silent and
  compounding.

## Alternatives considered

**Flat staking as the default, Kelly opt-in.** Genuinely defensible, and the
more conservative starting point. Rejected as the default because flat staking
ignores edge magnitude entirely — betting the same amount on a 1% edge and a
12% edge discards most of the information the model produces. Fractional Kelly
at a low fraction captures that information while staying far from the
aggressive region.

**Kelly with an explicit uncertainty adjustment** (sizing from the posterior
rather than the point estimate). Strictly better in principle, and reachable
later: the Bayesian hierarchical model is in scope specifically because it
produces a posterior. Rejected as the *default* because it requires a model
that does not exist yet, and a 25% fraction is a well-understood, robust
approximation of the same correction in the meantime.

## Consequences

- The staking interface must be pluggable from its first commit; the policies
  above are implementations against it, with no privileged status for the
  default beyond being the configured default.
- Backtests should report results across policies — 25% Kelly against flat
  staking against full Kelly on the same bet sequence — because the relevant
  question is never "did this make money" but "did this sizing rule beat the
  trivial one on a risk-adjusted basis."
- The default is deliberately a starting point, not a conclusion. It should be
  revisited against realised live calibration, not against backtest ROI, since
  backtest ROI is exactly the number an over-aggressive fraction flatters.

## Milestone note

This ADR binds the risk/staking milestone. It introduces no Milestone 2 code:
Milestone 2 defines domain vocabulary and interfaces for data, not staking
behaviour, and the staking interface lands with the layer that implements it.

## Revisit when

Live calibration data exists over a meaningful sample, or the Bayesian model
makes posterior-based sizing available.
