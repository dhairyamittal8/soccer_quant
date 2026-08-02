"""Tests for soccer_quant.core.identifiers.

The property these tests exist to defend is idempotent re-ingestion
(docs/ARCHITECTURE.md §5.3): the same natural key must produce the same
canonical ID everywhere, forever, and two different entities must never
produce the same one. Both halves matter — a non-deterministic ID breaks
Bronze replay, and a colliding ID silently merges two entities into one,
which is worse because nothing fails.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from soccer_quant.core.exceptions import DomainError
from soccer_quant.core.identifiers import (
    EntityType,
    derive_canonical_id,
    normalize_name,
)


class TestNormalizeName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Manchester United", "manchester united"),
            ("MANCHESTER UNITED", "manchester united"),
            ("  Manchester   United  ", "manchester united"),
            # Accents: providers are wildly inconsistent about these.
            ("Atlético Madrid", "atletico madrid"),
            ("Atletico Madrid", "atletico madrid"),
            # Punctuation becomes a space, so spaced and unspaced forms of
            # the same name converge instead of diverging.
            ("Brighton & Hove Albion", "brighton hove albion"),
            ("Brighton&Hove Albion", "brighton hove albion"),
            ("Bayer 04 Leverkusen.", "bayer 04 leverkusen"),
            # casefold, not lower: German sharp s folds to "ss", which
            # matters for Bundesliga club names.
            ("Weiß", "weiss"),
        ],
    )
    def test_normalizes_to_a_stable_form(self, raw: str, expected: str) -> None:
        assert normalize_name(raw) == expected

    def test_is_idempotent(self) -> None:
        # Normalizing an already-normalized name must be a no-op, or IDs
        # would differ depending on how many times a value passed through
        # the pipeline.
        once = normalize_name("Atlético Madrid")

        assert normalize_name(once) == once

    def test_returns_empty_for_input_with_no_substance(self) -> None:
        assert normalize_name("  ...  ") == ""


class TestDeriveCanonicalId:
    def test_is_deterministic_across_calls(self) -> None:
        first = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")
        second = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")

        assert first == second

    def test_is_prefixed_with_its_entity_type(self) -> None:
        # The prefix is what makes an ID self-describing in a log line or an
        # error message, without a lookup.
        team_id = derive_canonical_id(EntityType.TEAM, "Arsenal", "ENG")

        assert team_id.startswith("team-")

    def test_absorbs_provider_spelling_differences(self) -> None:
        # The whole point: six providers spelling one club six ways must
        # still resolve to one entity.
        canonical = derive_canonical_id(EntityType.TEAM, "Atlético Madrid", "ESP")

        assert derive_canonical_id(EntityType.TEAM, "ATLETICO MADRID", "ESP") == canonical
        assert derive_canonical_id(EntityType.TEAM, "  Atletico   Madrid ", "ESP") == canonical

    def test_different_entity_types_never_collide(self) -> None:
        # "Anfield" is both a venue and, in principle, a possible team name.
        # The type namespace is what keeps them apart.
        venue = derive_canonical_id(EntityType.VENUE, "Anfield")
        team = derive_canonical_id(EntityType.TEAM, "Anfield")

        assert venue != team

    def test_part_order_is_significant(self) -> None:
        # Home/away is not commutative: Arsenal v Chelsea and Chelsea v
        # Arsenal are different fixtures, and an ID scheme that conflated
        # them would merge two matches into one.
        home_first = derive_canonical_id(EntityType.FIXTURE, "Arsenal", "Chelsea")
        away_first = derive_canonical_id(EntityType.FIXTURE, "Chelsea", "Arsenal")

        assert home_first != away_first

    def test_part_boundaries_are_unambiguous(self) -> None:
        # ("ab", "c") and ("a", "bc") must differ. A naive concatenation
        # would collide here, and the resulting bug — two distinct entities
        # sharing an ID — is invisible until something downstream is wrong.
        assert derive_canonical_id(EntityType.TEAM, "ab", "c") != derive_canonical_id(
            EntityType.TEAM, "a", "bc"
        )

    def test_absent_part_differs_from_empty_part(self) -> None:
        # "no recorded country" and "country is the empty string" are
        # different facts and must not merge.
        absent = derive_canonical_id(EntityType.TEAM, "Arsenal", None)
        empty = derive_canonical_id(EntityType.TEAM, "Arsenal", "")

        assert absent != empty

    def test_dates_and_their_iso_text_agree(self) -> None:
        # The same logical value must hash identically no matter which code
        # path produced it — one adapter may parse to a date, another may
        # pass the string straight through.
        as_date = derive_canonical_id(EntityType.FIXTURE, "Arsenal", date(2025, 8, 16))
        as_text = derive_canonical_id(EntityType.FIXTURE, "Arsenal", "2025-08-16")

        assert as_date == as_text

    def test_accepts_datetime_parts(self) -> None:
        kickoff = datetime(2025, 8, 16, 14, 0, tzinfo=UTC)

        assert derive_canonical_id(EntityType.FIXTURE, "Arsenal", kickoff).startswith("fixture-")

    def test_signed_integers_do_not_collide_on_sign(self) -> None:
        # normalize_name treats "-" as incidental punctuation and strips it,
        # which is correct for a name but wrong for an integer: sign is the
        # value. -5 and 5 must not derive the same identifier.
        assert derive_canonical_id(EntityType.TEAM, "x", -5) != derive_canonical_id(
            EntityType.TEAM, "x", 5
        )

    def test_integers_do_not_collide_with_their_string_form(self) -> None:
        # Without a distinct tag, int(5) and str("5") both normalize to "5"
        # and would be indistinguishable natural-key parts.
        assert derive_canonical_id(EntityType.TEAM, 5) != derive_canonical_id(EntityType.TEAM, "5")

    def test_integers_are_still_deterministic(self) -> None:
        assert derive_canonical_id(EntityType.TEAM, "x", 7) == derive_canonical_id(
            EntityType.TEAM, "x", 7
        )

    def test_rejects_an_empty_natural_key(self) -> None:
        # An ID derived from nothing would be identical for every entity of
        # its type, silently merging all of them.
        with pytest.raises(DomainError, match="empty natural key"):
            derive_canonical_id(EntityType.TEAM)

    def test_rejects_a_natural_key_with_no_substance(self) -> None:
        with pytest.raises(DomainError, match="empty or null"):
            derive_canonical_id(EntityType.TEAM, "  ", None, "...")

    def test_rejects_bool_parts(self) -> None:
        # bool subclasses int in Python, so True is a *statically valid*
        # NaturalKeyPart that mypy cannot reject — and an unguarded True
        # would encode as "1" and collide with the integer 1. The runtime
        # guard is the only place this can be caught, which is why it exists.
        with pytest.raises(DomainError, match="bool"):
            derive_canonical_id(EntityType.TEAM, "Arsenal", True)
