"""Boundary validation between an adapter's output and Silver.

Turns candidate records in canonical shape into validated canonical records,
setting aside what fails with a reason code rather than discarding it. See
docs/ARCHITECTURE.md §5.3 and §5.3.1.
"""

from __future__ import annotations

from soccer_quant.data.validation.boundary import (
    QuarantinedRecord,
    QuarantineReason,
    ValidationOutcome,
    summarise,
    validate_records,
)

__all__ = [
    "QuarantineReason",
    "QuarantinedRecord",
    "ValidationOutcome",
    "summarise",
    "validate_records",
]
