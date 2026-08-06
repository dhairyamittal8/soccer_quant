"""CLI entry points that orchestrate the layers above into runnable
pipelines (ingest, build-features, train, backtest, price-live,
size-bet).

`live_pricing.py` is the `price-live`/`size-bet` path (Milestone 14
commit 1): predictions in, sized and risk-disposed paper bet
recommendations out, each carrying full lineage back to the model
registry. `live_loop.py` (commit 3) drives it from the event stream --
odds arrive, affected books re-price, recommendations publish -- with no
polling anywhere. The remaining entry points are still served directly by
their own layers' APIs, and gain a module here when one needs wiring that
belongs to no single layer.
"""

from __future__ import annotations

from soccer_quant.pipelines.live_loop import (
    LiveTradingLoop,
    RecommendationUpdate,
    WatchKey,
)
from soccer_quant.pipelines.live_pricing import (
    BetRecommendation,
    ModelLineage,
    latest_quotes,
    recommend,
    resolve_lineage,
)

__all__ = [
    "BetRecommendation",
    "LiveTradingLoop",
    "ModelLineage",
    "RecommendationUpdate",
    "WatchKey",
    "latest_quotes",
    "recommend",
    "resolve_lineage",
]
