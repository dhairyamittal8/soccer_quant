# Live board, 2026-12-03

Upcoming matches priced: **1**. Team news: Fantasy Premier League (Premier League only).
Fair = Betfair Exchange's de-vigged price, adjusted for live team news where available.
Model = log pool over Betfair, Dixon-Coles and Elo, shown for reference only.

| Date | League | Match | Fair H / D / A | Fair odds | Best price | Model H / D / A |
|:---|:---|:---|:---|:---|:---|:---|
| 2026-12-03 | Premier League | Tottenham v Fulham | 56% / 25% / 19% | 1.77 / 4.00 / 5.37 | 1.75 / 4.00 / 5.00 | 56% / 25% / 19% |

## Value bets (best price beats fair by > 6%, odds ≤ 5; 25% Kelly on a 1,000 bankroll, capped at 2%)

None right now. Most prices are fair most of the time; the rule is strict.

## Forward test

Accuracy on 2025-26 (never used for any choice), vs Betfair Exchange:

| Model | Log loss | Δ vs Betfair pre-closing, x10^-3 (95% CI) |
|:---|---:|:---|
| Elo | 1.0292 | +20.08 [+14.48, +25.66] |
| Dixon-Coles | 1.0452 | +36.03 [+20.28, +59.28] |
| Log-pool ensemble | 1.0104 | +1.26 [-0.10, +2.58] |
| Betfair Exchange pre-closing | 1.0091 | benchmark |
| Betfair Exchange closing | 1.0054 | -3.74 [-6.89, -0.27] |

Betting, with rules fixed on 2016-19 and never re-tuned:

| Season | Signal | Bets | Mean CLV vs Betfair close (95% CI) | Beat close | Flat ROI |
|:---|:---|---:|:---|---:|---:|
| 2025-26 | Line shopping vs Betfair (live rule) | 9 | +3.41% [-4.2%, +9.8%] | 78% | +37.2% |
| 2025-26 | Log-pool model value bets | 42 | -3.33% [-6.2%, +0.0%] | 33% | -34.6% |
| 2026-27 | Line shopping vs Betfair (live rule) | 9 | +7.01% [+1.4%, +10.3%] | 78% | -5.1% |
| 2026-27 | Log-pool model value bets | 13 | +1.62% [-4.8%, +6.9%] | 54% | +0.4% |
