"""Reference entities: the things fixtures and observations refer to.

Competitions, seasons, teams, players, and venues. These are the closed,
slowly-changing universe the rest of the data layer joins against — a few
thousand rows in total across every league in scope, changing at the pace of
promotions, relegations, and transfers rather than at the pace of matches.

They are `CanonicalRecord` rather than `TemporalRecord` because they are not
events. A team has no event time, and inventing one would invite the mistake
the record hierarchy exists to prevent (see `envelope.TemporalRecord`).

Natural keys here are chosen for *stability*, not convenience, because a
canonical ID is only as stable as the key it derives from: if a team's key
changes, the team becomes a different entity and every historical row
referencing it is orphaned. Where a genuinely stable key does not exist —
player names collide, and a name is not an identity — the key includes the
strongest available disambiguators, and the crosswalk layer (a later
milestone) handles what remains.
"""

from __future__ import annotations

from datetime import date
from typing import ClassVar

from pydantic import Field

from soccer_quant.core.identifiers import CanonicalId, EntityType, NaturalKeyPart
from soccer_quant.core.types import DateRange
from soccer_quant.data.schemas.envelope import CanonicalRecord

CountryCode = str
"""An ISO 3166-1 alpha-3 country code, e.g. "ENG", "ESP", "DEU".

Alpha-3 rather than alpha-2 because football's home nations are not ISO
countries: England, Scotland, Wales, and Northern Ireland need distinct codes,
and the football world consistently uses ENG/SCO/WAL/NIR. A strict ISO alpha-2
scheme would force all four into "GB" and merge four leagues into one.
"""


class Competition(CanonicalRecord):
    """A league or cup competition, e.g. the Premier League."""

    entity_type: ClassVar[EntityType] = EntityType.COMPETITION

    name: str = Field(min_length=1)
    country: CountryCode = Field(min_length=2, max_length=3)
    """The competition's country, or a confederation code for continental
    competitions (e.g. "UEF" for the Champions League), which have no single
    country but still need a namespace to keep their canonical IDs distinct."""

    tier: int | None = Field(default=None, ge=1)
    """League level: 1 for a top division, 2 for the second, and so on.

    `None` for cup and continental competitions, where a tier is not defined.
    Optional rather than defaulted to 1, because defaulting would make a cup
    indistinguishable from a top division in any query filtering on tier.
    """

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.name, self.country)


class Season(CanonicalRecord):
    """One edition of a competition, e.g. the Premier League's 2024-2025."""

    entity_type: ClassVar[EntityType] = EntityType.SEASON

    competition_id: CanonicalId
    label: str = Field(pattern=r"^\d{4}(-\d{4})?$")
    """The season's label: "2024-2025" for split-year seasons, "2024" for
    single-year ones (as used in the Nordic and North American calendars).

    Pattern-constrained because this label reaches canonical IDs, and a
    provider writing "24/25" where another writes "2024-2025" would mint two
    seasons for one competition year — splitting a season's matches across two
    entities, which corrupts every per-season aggregate downstream.
    """

    date_range: DateRange
    """First and last scheduled dates, inclusive.

    Used to attribute a fixture to a season when a provider gives dates but no
    season label, and to catch fixtures dated outside the season they claim.
    """

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        return (self.competition_id, self.label)


class Team(CanonicalRecord):
    """A club or national team."""

    entity_type: ClassVar[EntityType] = EntityType.TEAM

    name: str = Field(min_length=1)
    short_name: str | None = None
    country: CountryCode = Field(min_length=2, max_length=3)
    aliases: tuple[str, ...] = ()
    """Known alternative names, seeded by hand and extended by the crosswalk.

    Deliberately *not* part of the natural key. Aliases exist to resolve a
    provider's spelling onto this team; if they contributed to the identifier,
    then learning a new alias would change the team's ID and orphan its
    history — the resolution mechanism would break the identity it exists to
    protect.
    """

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # Name plus country, after normalization. Country disambiguates the
        # genuinely distinct clubs that share a name across leagues, of which
        # there are many.
        return (self.name, self.country)


class Player(CanonicalRecord):
    """An individual player."""

    entity_type: ClassVar[EntityType] = EntityType.PLAYER

    name: str = Field(min_length=1)
    birthdate: date | None = None
    """The primary disambiguator between same-named players.

    Optional because free-tier providers frequently omit it, and a record
    without a birthdate is still worth having. But its absence weakens the
    natural key materially — see the class docstring — so a player ingested
    without one should be treated as a lower-confidence resolution.
    """

    nationality: CountryCode | None = None
    aliases: tuple[str, ...] = ()

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # Player identity is the weakest in this module and the hardest
        # problem in the data layer. Name collisions are common, and neither
        # birthdate nor nationality is always available. This key is
        # best-effort: it separates most collisions, and the crosswalk's
        # review queue exists for the ones it does not. Two distinct players
        # sharing a name, a birthdate, and a nationality will merge here —
        # rare, but real, and the reason player-level features should carry
        # their resolution confidence rather than being trusted flatly.
        return (self.name, self.birthdate, self.nationality)


class Venue(CanonicalRecord):
    """A stadium or ground."""

    entity_type: ClassVar[EntityType] = EntityType.VENUE

    name: str = Field(min_length=1)
    city: str | None = None
    country: CountryCode | None = Field(default=None, min_length=2, max_length=3)

    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    """Coordinates, required for the weather join.

    Optional on the record because a venue is useful without them, but a venue
    lacking coordinates cannot have weather attached — which is why the
    weather ingestion step depends on resolved venues rather than resolving
    them itself.
    """

    def natural_key(self) -> tuple[NaturalKeyPart, ...]:
        # City is included because stadium names repeat across countries
        # ("Estadio Municipal" is not distinctive), and excluded values are
        # handled by normalization treating None distinctly from absent.
        return (self.name, self.city)
