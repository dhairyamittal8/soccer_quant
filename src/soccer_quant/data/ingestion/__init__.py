"""Bronze (raw, immutable) to silver (curated, validated) ingestion
pipelines. See docs/ARCHITECTURE.md §5.5.
"""

from __future__ import annotations

from soccer_quant.data.ingestion.pipeline import ingest

__all__ = ["ingest"]
