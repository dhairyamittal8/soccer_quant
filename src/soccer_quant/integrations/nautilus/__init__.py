"""NautilusTrader adapter boundary (ADR-0002, ADR-0007, ADR-0010)."""

from __future__ import annotations

from soccer_quant.integrations.nautilus.projection import (
    NautilusPredictionProjection,
    instrument_id_for,
    project_predictions,
)

__all__ = ["NautilusPredictionProjection", "instrument_id_for", "project_predictions"]
