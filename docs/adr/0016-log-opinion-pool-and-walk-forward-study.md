# ADR-0016 — Log opinion pooling for the ensemble; a walk-forward study as the evidence standard

- Status: Accepted
- Date: 2026-12-03
- Related: ADR-0004 (staking policy), ROADMAP M10 (`models/ensemble`),
  `reports/RESULTS.md`

## Context

Until now every model was validated on synthetic data or a handful of
hand-built fixtures; nothing had been scored on real matches against the
market it is meant to price. `soccer_quant.research` now runs the platform's
own models walk-forward over 50,808 real matches (10 leagues, 2012-13 to
2024-25), with every modelling and strategy choice made on 2016-19 and the
2019-25 seasons scored once.

That study found the M10 stacking ensemble was *worse* than the bookmaker's
opening price it was given as an input (+12 ×10⁻³ log loss on 22,956 test
matches). The cause is structural, not a tuning problem: the M10 combiner is
a softmax over a linear function of *probabilities*, a family that cannot
reproduce even one of its own inputs. Draw probabilities, which vary over a
narrow band, were flattened toward their mean.

## Decision

1. Add `models.ensemble.log_pool`: a logarithmic opinion pool,
   `p(k) ∝ exp(b_k + Σ_s w_s log p_s(k))`. It nests every source exactly
   (`w = 1` on that source, 0 elsewhere), so it can only improve on its best
   input by learning genuine corrections. It takes the same
   `EnsembleObservation`s as `models.ensemble.fit`, so the two are
   interchangeable. M10's combiner stays, both for comparison and because
   this ADR does not supersede its interface.
2. Fit both combiners, and Dixon-Coles, with exact analytic gradients and
   L-BFGS-B over vectorized objectives. Same optima (both objectives are
   smooth; the ensemble's is convex), and both are pinned to their original
   scalar implementations by tests. Dixon-Coles fits got ~80× faster and the
   ensemble ~40×, which is what makes weekly walk-forward refits practical.
3. The walk-forward study (`make research`) is the standard of evidence for
   any future model change: a change that does not move the held-out numbers
   in `reports/RESULTS.md` has not been shown to help.

## Consequences

- On held-out seasons the log pool ties Pinnacle's opening price
  (Δ −0.02 ×10⁻³, 95% CI [−0.33, +0.30]) and learns a weight of ~1.1 on the
  market and ~0 on everything else. Public-data models carry no information
  the sharp opening price lacks. That is a finding, not a failure, and the
  report says so.
- The measurable edge (positive, statistically significant closing-line
  value) comes from comparing soft books' prices against the sharp line, not
  from out-predicting it. Future work that wants to beat the market on
  accuracy needs information the market does not already price (lineups,
  injuries, xG feeds timed before the opening line), not more models over the
  same results data.
