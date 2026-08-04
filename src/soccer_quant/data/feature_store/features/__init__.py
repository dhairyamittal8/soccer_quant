"""Every production feature set, built on the M4 feature store
infrastructure:

- **M4.5** — `recent_form`, `rest_and_scheduling`, `home_away` (see
  docs/adr/0009-feature-store-scope-and-gold-storage.md's milestone note).
- **M5** — `elo`, pre-match Elo ratings.
- **M7** — the extended data domains: `xg_form`, `player_availability`,
  `weather_impact`, `referee_form`, and `market_odds`.

Each feature set's own module (`recent_form`, ...) exports its `DEFINITION`
and `compute` under those same two names — deliberately not re-exported
here, since re-exporting every module's identically-named symbols under one
namespace would require aliasing away the naming this package's modules
otherwise share on purpose. Import the specific module instead:
`from soccer_quant.data.feature_store.features import recent_form`.

What *is* re-exported is the shared machinery those modules compose from:
the build wiring (`build_feature_frame`) and the cross-entity joins each
of which serves more than one feature set — `team_match_history`,
`league_match_history`, and `match_winner_books`. These have distinct
names, so one namespace holds them without ambiguity.
"""

from __future__ import annotations

from soccer_quant.data.feature_store.features.build import TeamFeatureTransform, build_feature_frame
from soccer_quant.data.feature_store.features.league_history import (
    LeagueMatch,
    league_match_history,
)
from soccer_quant.data.feature_store.features.market_book import BookPrices, match_winner_books
from soccer_quant.data.feature_store.features.match_history import TeamMatch, team_match_history

__all__ = [
    "BookPrices",
    "LeagueMatch",
    "TeamFeatureTransform",
    "TeamMatch",
    "build_feature_frame",
    "league_match_history",
    "match_winner_books",
    "team_match_history",
]
