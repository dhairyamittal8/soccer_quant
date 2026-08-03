"""Engine-independent model predictions exported to downstream consumers.

`Prediction` is deliberately a value object in `core`, not an integration
record: models produce it from Feature Store outputs, and execution engines
consume it through adapters. This keeps prediction generation independent of
NautilusTrader (ADR-0010) and makes an engine replacement a rewrite of one
outer package rather than of every model's result type.
"""

from __future__ import annotations

from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict, Field, model_validator

from soccer_quant.core.identifiers import CanonicalId
from soccer_quant.core.markets import Runner
from soccer_quant.core.types import Confidence, DecimalOdds, UtcDatetime


class Prediction(BaseModel):
    """One model probability for one fixture-market-selection at one instant.

    `runner` is the existing type-safe pairing of the prediction's market and
    selection; its `market` and `selection` properties expose those two
    components without duplicating fields that could disagree. `fair_odds` is
    derived from `predicted_probability`, so it cannot be supplied at a value
    inconsistent with the probability the model emitted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fixture_id: CanonicalId
    runner: Runner
    model_version: str = Field(min_length=1)
    prediction_timestamp: UtcDatetime
    predicted_probability: float = Field(gt=0.0, le=1.0)
    fair_odds: DecimalOdds | None = None
    confidence: Confidence
    feature_set: str = Field(min_length=1)
    feature_set_version: str = Field(min_length=1)

    @model_validator(mode="after")
    def _derive_or_verify_fair_odds(self) -> Prediction:
        """Derive fair odds from probability, or reject a conflicting value."""
        with localcontext() as context:
            context.prec = 28
            expected = Decimal(1) / Decimal(str(self.predicted_probability))

        if self.fair_odds is None:
            object.__setattr__(self, "fair_odds", expected)
            return self
        if self.fair_odds != expected:
            raise ValueError(
                "fair_odds must equal 1 / predicted_probability: "
                f"got {self.fair_odds}, expected {expected}"
            )
        return self
