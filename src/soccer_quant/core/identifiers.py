"""Canonical identifiers, derived deterministically from natural keys.

Six providers refer to Manchester United six different ways and share no
common ID, so the system mints its own. The rule (docs/ARCHITECTURE.md §5.3)
is that a canonical ID is a **deterministic hash of the entity's natural
key**, never a random UUID.

That choice is what makes re-ingestion idempotent. With a random UUID, a
pipeline re-processing yesterday's Bronze payload would have to look up
whether it had already minted an ID for this team before it could write a
row — a database round-trip per record, and a race condition when two
ingestion runs overlap. With a derived hash, the same natural key produces
the same ID on every machine, in every process, forever, with no lookup and
no coordination. Rebuilding Silver from scratch reproduces byte-identical
IDs, which is what makes the Bronze-replay guarantee real rather than
theoretical.

The cost, stated plainly: a canonical ID is only as stable as the natural key
it is derived from. If a team's normalized name changes, its ID changes, and
it becomes a different entity as far as the system is concerned. This is why
name normalization below is deliberately aggressive, why the crosswalk layer
(a later milestone) exists to map provider-native identities onto canonical
ones rather than re-deriving them per provider, and why natural keys should
be chosen from the most stable fields available — not the most convenient.
"""

from __future__ import annotations

import hashlib
import unicodedata
from datetime import date, datetime
from enum import StrEnum
from typing import NewType

from soccer_quant.core.exceptions import DomainError

CanonicalId = NewType("CanonicalId", str)
"""A stable, system-owned identifier for one canonical entity.

A `NewType` over `str` rather than a bare `str`: the values are strings at
runtime with no wrapper cost, but mypy will reject passing a raw string, a
provider-native ID, or another entity's ID where a `CanonicalId` is expected.
Given how many identifier-shaped strings move through this system, that
distinction is worth having the type checker enforce.
"""

_DIGEST_LENGTH = 24
"""Hex characters of digest retained — 96 bits.

Enough that collisions are not a practical concern at this system's scale
(tens of millions of records across all entity types), while keeping IDs
short enough to read in a log line or a query result without wrapping.
"""

_PART_SEPARATOR = "\x1f"
"""ASCII unit separator, joining natural-key parts before hashing.

A character that cannot occur in normalized input, so that the parts
("ab", "c") and ("a", "bc") cannot hash to the same value. Using a printable
separator like "|" would leave that ambiguity open for any input containing
it.
"""

_NULL_PART = "\x00"
"""Sentinel for an absent key part, distinct from an empty string.

`None` and `""` must not produce the same identifier: "this team has no
recorded country" and "this team's country is the empty string" are
different facts, and collapsing them would silently merge two entities.
"""

_INT_TAG = "\x02"
"""Prefix marking an encoded integer, distinct from normalized text.

`normalize_name` never produces this character (it only ever emits lowercase
letters, digits, and single spaces), so a tagged integer can never collide
with a string or date part. The tag also means an integer is never routed
through `normalize_name` at all — see `_encode_part` for why that matters.
"""


class EntityType(StrEnum):
    """The canonical entity types, and the namespace each ID is minted in.

    Included in the hash input and as a human-readable prefix on the ID, so
    that two entities with coincidentally identical natural keys — a team and
    a venue both named "Anfield", say — can never collide, and so that an ID
    appearing in a log or an error message identifies what it refers to
    without a lookup.
    """

    COMPETITION = "competition"
    SEASON = "season"
    TEAM = "team"
    PLAYER = "player"
    VENUE = "venue"
    FIXTURE = "fixture"
    MATCH_RESULT = "match_result"
    MATCH_TEAM_STATS = "match_team_stats"
    PLAYER_MATCH_STATS = "player_match_stats"
    TEAM_RATING = "team_rating"
    MARKET_VALUE = "market_value"
    TRANSFER_EVENT = "transfer_event"
    ODDS_QUOTE = "odds_quote"
    WEATHER_OBSERVATION = "weather_observation"
    PLAYER_AVAILABILITY = "player_availability"
    REFEREE = "referee"
    REFEREE_MATCH_STATS = "referee_match_stats"


type NaturalKeyPart = str | int | date | datetime | None
"""A value admissible as part of a natural key.

Deliberately narrow. `float` is excluded because its text representation is
not reliably stable across platforms and parsers, and an identifier that
differs by a floating-point rounding difference is an identifier that
silently splits one entity into two.
"""


def normalize_name(value: str) -> str:
    """Reduce a name to a stable form for identity comparison.

    Applies, in order: Unicode NFKD decomposition, removal of combining
    marks, removal of punctuation, case folding, and whitespace collapsing.
    So "Atlético Madrid", "Atletico  Madrid", and "ATLETICO MADRID." all
    reduce to "atletico madrid".

    The aggressiveness is deliberate. Provider names differ in accents,
    punctuation, and casing far more often than they differ in substance, and
    every such difference that survives normalization becomes a spurious
    second entity. What normalization cannot fix — "Man Utd" versus
    "Manchester United" — is the crosswalk layer's job, via alias tables and
    fuzzy matching; this function handles only the mechanical differences,
    and handles them the same way every time.

    Case folding rather than lowercasing: `str.casefold` handles cases
    `str.lower` does not (German "ß" folds to "ss"), which matters for
    Bundesliga club names.

    Args:
        value: A provider-supplied or canonical name.

    Returns:
        The normalized form. May be empty if `value` contained nothing but
        punctuation and whitespace — callers deriving an identifier should
        treat that as a bad key, not as a valid entity.
    """
    decomposed = unicodedata.normalize("NFKD", value)
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Punctuation becomes a space rather than being deleted, so that
    # "Brighton&Hove" and "Brighton & Hove" converge instead of producing
    # "brightonhove" and "brighton hove".
    depunctuated = "".join(
        " " if unicodedata.category(ch).startswith("P") else ch for ch in without_marks
    )
    return " ".join(depunctuated.casefold().split())


def _render_part(part: str | date | datetime) -> str:
    """Render a string, date, or datetime part as text, before normalization.

    Each type gets exactly one textual form. ISO 8601 for dates and
    datetimes because it is the form every provider and every serialization
    boundary already agrees on.

    Integers are handled separately in `_encode_part`, not here — see its
    docstring for why they cannot go through the same path.
    """
    match part:
        case datetime() | date():
            # `datetime` is a subclass of `date`, so both are handled here;
            # `isoformat` dispatches to the right one.
            return part.isoformat()
        case str():
            return part


def _encode_part(part: NaturalKeyPart) -> str:
    """Render a natural-key part to text and normalize it for hashing.

    Strings, dates, and datetimes are rendered to text and then normalized —
    separate steps applied to *every* part, which is what makes the encoding
    path-independent: a date that reached us as a `date` object and the same
    date that reached us as the string "2025-08-16" both render to
    "2025-08-16" and then normalize to the same text, so they hash
    identically. If normalization were applied only to values that arrived
    as strings, the same fixture ingested by two adapters — one parsing
    dates, one not — would mint two different IDs, and the duplicate would
    be invisible until something downstream disagreed. This works because
    `normalize_name` is idempotent: normalizing an already-normalized value
    is a no-op, so it is safe to apply unconditionally.

    Integers are deliberately **not** routed through that path. `normalize_name`
    strips punctuation — including a leading "-" — because punctuation is
    incidental in a *name*. It is not incidental in an integer: sign is the
    value's meaning, and `normalize_name(str(-5))` and `normalize_name(str(5))`
    both reduce to "5", silently merging two different natural keys. Integers
    are instead tagged with a control character `normalize_name` never
    produces, which both preserves the sign and guarantees an integer can
    never collide with a string or date part that happens to render as the
    same digits.
    """
    if part is None:
        return _NULL_PART
    if isinstance(part, bool):
        # Checked before `int`, since `bool` is a subclass of `int` in
        # Python: without this, `True` would tag as `f"{_INT_TAG}1"`,
        # colliding with the integer 1.
        raise DomainError("bool is not a valid natural-key part; use an explicit string")
    if isinstance(part, int):
        return f"{_INT_TAG}{part}"
    return normalize_name(_render_part(part))


def derive_canonical_id(entity_type: EntityType, *parts: NaturalKeyPart) -> CanonicalId:
    """Derive a deterministic canonical ID from an entity's natural key.

    Args:
        entity_type: The entity's namespace. Participates in the hash, so
            identical natural keys under different types never collide.
        *parts: The natural key, in a fixed order. Order is significant:
            (home_team, away_team) must not hash the same as
            (away_team, home_team), because those are different fixtures.

    Returns:
        An ID of the form ``"<entity_type>-<24 hex chars>"``, e.g.
        ``"team-3f9a1c7d20b84e6f5a0c9d12"``.

    Raises:
        DomainError: If no parts are supplied, or if every part normalizes to
            nothing. An identifier derived from an empty key would be the same
            for every entity of that type, silently merging all of them — so
            this fails loudly rather than returning a plausible-looking ID.

    Example:
        >>> derive_canonical_id(EntityType.TEAM, "Atlético Madrid", "ESP")
        'team-...'
    """
    if not parts:
        raise DomainError(f"cannot derive a {entity_type} ID from an empty natural key")

    encoded = [_encode_part(part) for part in parts]
    if all(part in ("", _NULL_PART) for part in encoded):
        raise DomainError(
            f"cannot derive a {entity_type} ID: every natural-key part was empty or null"
        )

    payload = _PART_SEPARATOR.join([entity_type.value, *encoded])
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]
    return CanonicalId(f"{entity_type.value}-{digest}")
