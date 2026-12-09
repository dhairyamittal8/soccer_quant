# Live board, 2026-12-09

Upcoming matches priced: **12**. Team news: none.
Fair = Betfair Exchange's de-vigged price, adjusted for live team news where available.
Model = log pool over Betfair, Dixon-Coles and Elo, shown for reference only.

| Date | League | Match | Fair H / D / A | Fair odds | Best price | Model H / D / A |
|:---|:---|:---|:---|:---|:---|:---|
| 2026-12-09 | Championship | Derby v Bristol City | 38% / 28% / 34% | 2.62 / 3.54 / 2.97 | 2.50 / 3.40 / 2.75 | 37% / 29% / 34% |
| 2026-12-09 | Championship | Lincoln v Stoke | 29% / 29% / 42% | 3.43 / 3.43 / 2.40 | 3.10 / 3.30 / 2.37 | 30% / 30% / 41% |
| 2026-12-09 | Championship | Preston v Portsmouth | 33% / 30% / 38% | 3.08 / 3.38 / 2.64 | 3.00 / 3.25 / 2.45 | 32% / 30% / 38% |
| 2026-12-09 | Championship | Southampton v Burnley | 59% / 21% / 20% | 1.70 / 4.66 / 5.07 | 1.66 / 4.33 / 4.75 | 59% / 22% / 20% |
| 2026-12-09 | Serie B | Arezzo v Cesena | 31% / 30% / 38% | 3.18 / 3.29 / 2.62 | 3.00 / 3.20 / 2.40 | 31% / 31% / 38% |
| 2026-12-09 | Serie B | Catanzaro v Virtus Entella | 45% / 29% / 26% | 2.24 / 3.42 / 3.84 | 2.10 / 3.30 / 3.40 | 43% / 30% / 27% |
| 2026-12-09 | Serie B | Empoli v Sudtirol | 38% / 30% / 32% | 2.65 / 3.33 / 3.11 | 2.45 / 3.20 / 2.87 | 38% / 31% / 32% |
| 2026-12-09 | Serie B | Palermo v Cremonese | 53% / 25% / 23% | 1.90 / 4.06 / 4.38 | 1.87 / 3.60 / 4.00 | 53% / 25% / 22% |
| 2026-12-09 | Serie B | Verona v Avellino | 55% / 25% / 20% | 1.83 / 3.94 / 5.02 | 1.73 / 3.75 / 4.50 | 56% / 25% / 19% |
| 2026-12-09 | La Liga 2 | Castellon v Eibar | 60% / 22% / 18% | 1.67 / 4.48 / 5.57 | 1.58 / 4.20 / 5.25 | 61% / 22% / 17% |
| 2026-12-09 | La Liga 2 | Granada v Tenerife | 53% / 26% / 20% | 1.87 / 3.78 / 4.98 | 1.93 / 3.40 / 4.10 | 53% / 27% / 20% |

## Value bets (best price beats fair by > 6%, odds ≤ 5; 25% Kelly on a 1,000 bankroll, capped at 2%)

None right now. Most prices are fair most of the time; the rule is strict.

## Forward test

Accuracy on 2025-26 (never used for any choice), vs Betfair Exchange:

| Model | Log loss | Δ vs Betfair pre-closing, x10^-3 (95% CI) |
|:---|---:|:---|
| Elo | 1.0293 | +20.16 [+14.21, +26.07] |
| Dixon-Coles | 1.0460 | +36.85 [+20.51, +60.27] |
| Log-pool ensemble | 1.0089 | -0.20 [-1.14, +0.73] |
| Betfair Exchange pre-closing | 1.0091 | benchmark |
| Betfair Exchange closing | 1.0054 | -3.74 [-6.89, -0.27] |

Betting, with rules fixed on 2016-19 and never re-tuned:

| Season | Signal | Bets | Mean CLV vs Betfair close (95% CI) | Beat close | Flat ROI |
|:---|:---|---:|:---|---:|---:|
| 2025-26 | Line shopping vs Betfair (live rule) | 9 | +3.41% [-4.2%, +9.8%] | 78% | +37.2% |
| 2025-26 | Log-pool model value bets | 22 | +0.09% [-3.0%, +3.6%] | 55% | -1.9% |
| 2026-27 | Line shopping vs Betfair (live rule) | 9 | +7.01% [+1.4%, +10.3%] | 78% | -5.1% |
| 2026-27 | Log-pool model value bets | 9 | +7.49% [+3.1%, +10.3%] | 78% | -5.1% |
