"""CLI entry points that orchestrate the layers above into runnable
pipelines (ingest, build-features, train, backtest, price-live,
size-bet).

`live_pricing.py` is the `price-live`/`size-bet` path (Milestone 14
commit 1): predictions in, sized and risk-disposed paper bet
recommendations out, each carrying full lineage back to the model
registry. The remaining entry points are still served directly by their
own layers' APIs, and gain a module here when one needs wiring that
belongs to no single layer.
"""

from __future__ import annotations

from soccer_quant.pipelines.live_pricing import (
    BetRecommendation,
    ModelLineage,
    latest_quotes,
    recommend,
    resolve_lineage,
)

__all__ = [
    "BetRecommendation",
    "ModelLineage",
    "latest_quotes",
    "recommend",
    "resolve_lineage",
]
