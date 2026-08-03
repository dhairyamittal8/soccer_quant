"""Tests for soccer_quant.data.feature_store.duckdb_parquet.

Three things matter for a Gold store: values round-trip through Parquet
without corruption (including `None`, which JSON and Parquet both have
ways to get wrong), a store never serves another feature set's rows or a
different store's directory, and reading `as_of` a point between two
published snapshots returns the older one — Gold's own version of the
"newest version wins, but only among what was already known" rule Silver
already enforces.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from soccer_quant.core.exceptions import ImmutabilityError
from soccer_quant.core.identifiers import EntityType, derive_canonical_id
from soccer_quant.data.feature_store.duckdb_parquet import DuckDbParquetFeatureStore
from soccer_quant.data.feature_store.ports import FeatureFrame, FeatureRow

T0 = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
T1 = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
T2 = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)

ARSENAL = derive_canonical_id(EntityType.TEAM, "Arsenal")
CHELSEA = derive_canonical_id(EntityType.TEAM, "Chelsea")


def _store(tmp_path: Path) -> DuckDbParquetFeatureStore:
    return DuckDbParquetFeatureStore(tmp_path, "rest_days", "v1")


class TestWriteAndReadRoundTrip:
    def test_values_round_trip_including_every_feature_value_type(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(
                    FeatureRow(
                        entity_id=ARSENAL,
                        values={
                            "rest_days": 4.5,
                            "matches_played": 10,
                            "form": "WWDLW",
                            "is_derby": False,
                            "unavailable": None,
                        },
                    ),
                ),
            )
        )

        frame = store.get_features([ARSENAL], T0)

        row = frame.get(ARSENAL)
        assert row is not None
        assert row.values == {
            "rest_days": 4.5,
            "matches_played": 10,
            "form": "WWDLW",
            "is_derby": False,
            "unavailable": None,
        }

    def test_a_frame_for_a_different_feature_set_is_rejected(self, tmp_path: Path) -> None:
        store = _store(tmp_path)

        with pytest.raises(ValueError, match="rest_days"):
            store.write_frame(FeatureFrame(feature_set="other", feature_set_version="v1", as_of=T0))

    def test_writing_an_empty_frame_is_a_no_op(self, tmp_path: Path) -> None:
        store = _store(tmp_path)

        store.write_frame(FeatureFrame(feature_set="rest_days", feature_set_version="v1", as_of=T0))

        assert store.get_features([ARSENAL], T0).rows == ()


class TestRepublishingAtTheSameAsOf:
    def test_republishing_identical_rows_is_a_no_op(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        frame = FeatureFrame(
            feature_set="rest_days",
            feature_set_version="v1",
            as_of=T0,
            rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
        )

        store.write_frame(frame)
        store.write_frame(frame)  # a routine re-run must not duplicate rows

        assert len(store.get_features([ARSENAL], T0).rows) == 1

    def test_republishing_different_content_at_the_same_as_of_is_rejected(
        self, tmp_path: Path
    ) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )

        with pytest.raises(ImmutabilityError):
            store.write_frame(
                FeatureFrame(
                    feature_set="rest_days",
                    feature_set_version="v1",
                    as_of=T0,
                    rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 4.0}),),
                )
            )


class TestPointInTimeReads:
    def test_no_snapshot_at_or_before_as_of_yields_an_empty_frame(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T1,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 4.0}),),
            )
        )

        frame = store.get_features([ARSENAL], T0)

        assert frame.rows == ()

    def test_a_cutoff_between_two_snapshots_reads_the_older_one(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T2,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 9.0}),),
            )
        )

        frame = store.get_features([ARSENAL], T1)

        row = frame.get(ARSENAL)
        assert row is not None
        assert row.values == {"rest_days": 3.0}

    def test_a_cutoff_at_or_after_the_newest_snapshot_reads_it(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T2,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 9.0}),),
            )
        )

        frame = store.get_features([ARSENAL], T2)

        row = frame.get(ARSENAL)
        assert row is not None
        assert row.values == {"rest_days": 9.0}


class TestEntityFiltering:
    def test_only_the_requested_entities_are_returned(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(
                    FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),
                    FeatureRow(entity_id=CHELSEA, values={"rest_days": 5.0}),
                ),
            )
        )

        frame = store.get_features([ARSENAL], T0)

        assert [row.entity_id for row in frame.rows] == [ARSENAL]

    def test_an_empty_entity_ids_request_returns_no_rows(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        store.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )

        assert store.get_features([], T0).rows == ()


class TestStoreIsolation:
    def test_two_stores_under_the_same_root_do_not_share_rows(self, tmp_path: Path) -> None:
        rest_days = DuckDbParquetFeatureStore(tmp_path, "rest_days", "v1")
        recent_form = DuckDbParquetFeatureStore(tmp_path, "recent_form", "v1")
        rest_days.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )

        assert recent_form.get_features([ARSENAL], T0).rows == ()

    def test_two_versions_of_the_same_feature_set_do_not_share_rows(self, tmp_path: Path) -> None:
        v1 = DuckDbParquetFeatureStore(tmp_path, "rest_days", "v1")
        v2 = DuckDbParquetFeatureStore(tmp_path, "rest_days", "v2")
        v1.write_frame(
            FeatureFrame(
                feature_set="rest_days",
                feature_set_version="v1",
                as_of=T0,
                rows=(FeatureRow(entity_id=ARSENAL, values={"rest_days": 3.0}),),
            )
        )

        assert v2.get_features([ARSENAL], T0).rows == ()


class TestManyRowsAndSnapshots:
    def test_reads_stay_correct_at_scale(self, tmp_path: Path) -> None:
        """Stands in for a performance test: this codebase has no benchmarking
        harness to assert wall-clock bounds against without inventing one
        speculatively, so what is checked here is that correctness — reading
        the right snapshot, filtering to the right entities — holds when the
        store has many rows across many published snapshots to scan, not
        just the single-row cases above.
        """
        store = _store(tmp_path)
        entity_ids = [derive_canonical_id(EntityType.TEAM, f"Team {i}") for i in range(200)]
        for snapshot_index, as_of in enumerate((T0, T1, T2)):
            store.write_frame(
                FeatureFrame(
                    feature_set="rest_days",
                    feature_set_version="v1",
                    as_of=as_of,
                    rows=tuple(
                        FeatureRow(entity_id=entity_id, values={"rest_days": float(snapshot_index)})
                        for entity_id in entity_ids
                    ),
                )
            )

        frame = store.get_features(entity_ids[:5], T1)

        assert len(frame.rows) == 5
        assert all(row.values["rest_days"] == 1.0 for row in frame.rows)
