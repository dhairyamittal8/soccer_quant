"""Projection of canonical predictions into NautilusTrader identifiers.

This is deliberately the only package importing ``nautilus_trader``. The
input remains `core.predictions.Prediction`, not an engine type, and the output
is an adapter-owned catalog projection. It is reproducible from canonical
Prediction artifacts and carries no authority over Gold or Feature Store data
(ADR-0002, ADR-0007, ADR-0010).

M5 maps Match Winner predictions only. A complete order needs an executable
price and stake, which belong to signal-time pricing and M12 staking,
respectively; this adapter therefore maps the fixture-market-selection to the
Nautilus instrument identity but does not invent an order from a probability.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256

from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue

from soccer_quant.core.markets import MarketType
from soccer_quant.core.predictions import Prediction

_VENUE = Venue("SYNTH")
"""A Nautilus synthetic venue: these projected instruments are derived
research artifacts, not a claim that a particular exchange offered them."""


@dataclass(frozen=True, slots=True)
class NautilusPredictionProjection:
    """One canonical Prediction mapped to its deterministic Nautilus identity."""

    prediction: Prediction
    instrument_id: InstrumentId


def instrument_id_for(prediction: Prediction) -> InstrumentId:
    """Map one Match Winner prediction to a stable synthetic instrument ID.

    The hash input contains the canonical fixture ID and all runner key parts,
    so each fixture-market-selection maps one-to-one without a provider-native
    Betfair market or selection ID. Those provider IDs are intentionally not
    fabricated: when an exchange adapter supplies them, it can widen this
    outer adapter without changing Prediction or any domain layer.
    """
    if prediction.runner.market.market_type is not MarketType.MATCH_WINNER:
        raise ValueError(
            "M5 Nautilus catalog projection supports Match Winner predictions only; "
            f"got {prediction.runner.market.market_type.value!r}"
        )
    identity = "|".join((str(prediction.fixture_id), *prediction.runner.key_parts))
    symbol = Symbol(f"SQ-{sha256(identity.encode()).hexdigest()[:24].upper()}")
    return InstrumentId(symbol, _VENUE)


def project_predictions(
    predictions: Iterable[Prediction],
) -> tuple[NautilusPredictionProjection, ...]:
    """Build the reproducible Nautilus catalog projection for predictions.

    The return value is a derived artifact, never a canonical store. Callers
    pin the predictions' model and Feature Store versions before persisting or
    loading this adapter-owned projection, as ADR-0007 requires.
    """
    return tuple(
        NautilusPredictionProjection(
            prediction=prediction, instrument_id=instrument_id_for(prediction)
        )
        for prediction in predictions
    )
