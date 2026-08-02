"""The betting market taxonomy: what can be bet on, and what settles how.

Scope and ordering come from ADR-0003 and docs/ARCHITECTURE.md §6.1: Match
Winner, Over/Under 2.5, and Both Teams To Score are the v1 pricing surface;
Asian Handicap and Draw No Bet follow; Correct Score is future work. All six
are defined here **now**, because odds are ingested against this taxonomy from
the first adapter onward, and widening it after history exists would mean
reprocessing that history.

Two design choices carry most of the weight in this module.

**Illegal combinations are unrepresentable, not merely invalid.** The obvious
alternative — `(market_type: enum, line: float | None, selection: str)` — can
express "Both Teams To Score with a line of 2.5" and "an Over selection on a
Match Winner market", so every consumer has to re-check that it did not get
one. Here a market is a type together with exactly the parameters that type
has, and a `Runner` binds a market to a selection drawn from that market's own
selection type. `BothTeamsToScoreRunner` has nowhere to put a line, and
`MatchWinnerRunner` will not accept `OverUnderSelection.OVER`. The check
happens once, in the type system, instead of at every call site that remembers.

**Settlement semantics are declared from the start**, though nothing settles
bets until the pricing milestone. These markets do not all resolve win/lose:
Draw No Bet voids the stake on a draw, a whole-number Asian Handicap pushes
when the adjusted margin is exactly zero, and a quarter-line handicap splits
the stake across two lines so a single bet can half-win or half-lose. A
taxonomy that could not express "voided" or "half-won" would have to be
reopened — and the odds history re-keyed — to add them later. The capability
lives here; the code that acts on it arrives with pricing.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from soccer_quant.core.types import Score


class MarketType(StrEnum):
    """The markets this platform knows how to represent."""

    MATCH_WINNER = "match_winner"
    """1X2. Home win, draw, or away win, at full time."""

    OVER_UNDER = "over_under"
    """Total goals scored by both teams, against a line."""

    BOTH_TEAMS_TO_SCORE = "both_teams_to_score"
    """Whether both teams score at least once."""

    ASIAN_HANDICAP = "asian_handicap"
    """Match winner with a goal handicap applied to the home team."""

    DRAW_NO_BET = "draw_no_bet"
    """Match winner with the draw voided rather than losing."""

    CORRECT_SCORE = "correct_score"
    """The exact final scoreline."""


class MarketPhase(StrEnum):
    """When a market enters the pricing surface (ADR-0003).

    Carried on the market type itself so that "is this market in scope yet"
    is answerable from the domain model rather than from a constant kept in
    sync by hand somewhere else. A market being *representable* (all six are,
    from Milestone 2) and *priced* (three are, in v1) are different questions,
    and conflating them is how ingestion silently starts collecting data
    nothing consumes — or, worse, how pricing silently starts quoting a market
    nobody validated.
    """

    V1 = "v1"
    LATER = "later"
    FUTURE = "future"


class SettlementRule(StrEnum):
    """How a market resolves a stake against an outcome.

    Declared now, applied at the pricing milestone. The distinctions matter
    for exposure accounting long before they matter for payout: a market that
    can push or half-lose has a different risk profile from one that cannot,
    and treating them alike overstates realised variance.
    """

    WIN_LOSE = "win_lose"
    """Binary. The stake is either returned with profit, or lost."""

    WIN_LOSE_VOID = "win_lose_void"
    """As WIN_LOSE, plus an outcome that returns the stake — Draw No Bet."""

    WIN_LOSE_PUSH = "win_lose_push"
    """As WIN_LOSE, plus a tie against the line that returns the stake.

    A whole-number Asian Handicap or an Over/Under on a whole-number total.
    """

    WIN_LOSE_SPLIT = "win_lose_split"
    """The stake is split across two adjacent lines, so half can win or lose.

    Quarter lines (e.g. -0.25, +0.75). The reason a settled bet's return
    cannot be modelled as a single win/lose flag.
    """


def _quarter_increment(value: Decimal) -> Decimal:
    """Require a line to fall on a quarter-goal increment, and fix its scale.

    Asian lines move in quarters: ..., -0.25, 0, +0.25, +0.5, ... A line off
    that grid is a parsing error every time — most often a provider's
    "0,25" decimal comma read as something else — and accepting it would
    produce a market that cannot settle under any of the rules above.

    The value is quantized to two decimal places rather than normalized.
    `Decimal.normalize()` would be the obvious choice for a canonical form,
    but it renders values like 100 in scientific notation ("1E+2"), which
    would then flow into identifiers and log lines. Fixing the scale gives a
    stable textual form with no such surprise.
    """
    if (value * 4) % 1 != 0:
        raise ValueError(f"line must fall on a quarter-goal increment, got {value}")
    return value.quantize(Decimal("0.01"))


GoalLine = Annotated[Decimal, Field(gt=Decimal("0")), AfterValidator(_quarter_increment)]
"""A total-goals line for an Over/Under market, e.g. 2.5.

Strictly positive: a total-goals line of zero or below has no meaning, since
every match's total is at least zero and "over -0.5" is not a market.
"""

HandicapLine = Annotated[Decimal, AfterValidator(_quarter_increment)]
"""A goal handicap applied to the home team, e.g. -0.5, 0, +1.25.

Signed, and zero is valid (a level handicap, which pushes on a draw). The
convention throughout this system is that the handicap is stated **from the
home team's perspective** and added to the home team's goals before comparing:
a home team giving a one-goal start is -1.
"""


# --------------------------------------------------------------------------
# Selections — one type per market, so a market cannot take another's
# --------------------------------------------------------------------------


class MatchWinnerSelection(StrEnum):
    """The three outcomes of a 1X2 market."""

    HOME = "home"
    DRAW = "draw"
    AWAY = "away"


class OverUnderSelection(StrEnum):
    """Whether total goals finish above or below the line."""

    OVER = "over"
    UNDER = "under"


class BothTeamsToScoreSelection(StrEnum):
    """Whether both teams scored."""

    YES = "yes"
    NO = "no"


class TeamSelection(StrEnum):
    """A two-way team pick, used by Asian Handicap and Draw No Bet.

    Shared between those two markets rather than duplicated per market:
    both genuinely admit exactly home or away, so a shared type is accurate
    rather than a convenience. It is still impossible to put this selection on
    a Match Winner market, because the runner types below bind each market to
    its own selection type.
    """

    HOME = "home"
    AWAY = "away"


# --------------------------------------------------------------------------
# Markets — a type together with exactly the parameters that type has
# --------------------------------------------------------------------------


class _MarketBase(BaseModel):
    """Shared configuration for every market.

    Frozen so a market can be a dict key — pricing groups runners by their
    market to compute overround — and so a market recorded on an odds quote
    cannot drift from the quote it describes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class MatchWinnerMarket(_MarketBase):
    """1X2: home win, draw, or away win at full time. The v1 starting point."""

    market_type: Literal[MarketType.MATCH_WINNER] = MarketType.MATCH_WINNER

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.V1

    @property
    def settlement_rule(self) -> SettlementRule:
        return SettlementRule.WIN_LOSE


class OverUnderMarket(_MarketBase):
    """Total goals against a line. v1 prices the 2.5 line only (ADR-0003).

    The line is carried as data from the start even though only 2.5 is
    priced, so that adding lines later is a coverage change rather than a
    schema migration over ingested history.
    """

    market_type: Literal[MarketType.OVER_UNDER] = MarketType.OVER_UNDER
    line: GoalLine

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.V1

    @property
    def settlement_rule(self) -> SettlementRule:
        return _line_settlement_rule(self.line)


class BothTeamsToScoreMarket(_MarketBase):
    """Whether both teams score at least once."""

    market_type: Literal[MarketType.BOTH_TEAMS_TO_SCORE] = MarketType.BOTH_TEAMS_TO_SCORE

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.V1

    @property
    def settlement_rule(self) -> SettlementRule:
        return SettlementRule.WIN_LOSE


class AsianHandicapMarket(_MarketBase):
    """Match winner with a goal handicap applied to the home team.

    The market whose settlement is least like the others: depending on the
    line, a bet can win, lose, push, or half-win. See `_line_settlement_rule`.
    """

    market_type: Literal[MarketType.ASIAN_HANDICAP] = MarketType.ASIAN_HANDICAP
    line: HandicapLine

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.LATER

    @property
    def settlement_rule(self) -> SettlementRule:
        return _line_settlement_rule(self.line)


class DrawNoBetMarket(_MarketBase):
    """Match winner with the draw voiding the stake rather than losing it."""

    market_type: Literal[MarketType.DRAW_NO_BET] = MarketType.DRAW_NO_BET

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.LATER

    @property
    def settlement_rule(self) -> SettlementRule:
        return SettlementRule.WIN_LOSE_VOID


class CorrectScoreMarket(_MarketBase):
    """The exact final scoreline.

    Future work: it needs a scoreline distribution with accuracy in the tail,
    which no model in the roadmap produces credibly until the goals models are
    validated.
    """

    market_type: Literal[MarketType.CORRECT_SCORE] = MarketType.CORRECT_SCORE

    @property
    def phase(self) -> MarketPhase:
        return MarketPhase.FUTURE

    @property
    def settlement_rule(self) -> SettlementRule:
        return SettlementRule.WIN_LOSE


def _line_settlement_rule(line: Decimal) -> SettlementRule:
    """Derive how a line-based market settles, from the line itself.

    Shared by Over/Under and Asian Handicap because the rule is the same in
    both: what changes is what the line is compared against (total goals
    versus goal margin), not how a tie or a quarter line resolves.

    - Whole line (e.g. 0, -1, 2.0): the outcome can land exactly on it, so a
      tie against the line pushes.
    - Half line (e.g. -0.5, 2.5): nothing can land exactly on it, so the
      market is strictly binary. This is why 2.5 is the v1 Over/Under line —
      it has the simplest settlement of any total.
    - Quarter line (e.g. -0.25, 0.75): the stake splits across the two
      adjacent lines, so half of it can win or push independently.
    """
    scaled = line * 4
    if scaled % 4 == 0:
        return SettlementRule.WIN_LOSE_PUSH
    if scaled % 2 == 0:
        return SettlementRule.WIN_LOSE
    return SettlementRule.WIN_LOSE_SPLIT


Market = Annotated[
    MatchWinnerMarket
    | OverUnderMarket
    | BothTeamsToScoreMarket
    | AsianHandicapMarket
    | DrawNoBetMarket
    | CorrectScoreMarket,
    Field(discriminator="market_type"),
]
"""Any market, discriminated by `market_type` when parsed from serialized data.

The discriminator is what lets a stored odds quote round-trip back into the
correct market class without a hand-written dispatch, and what makes an
unrecognised market type a validation error at the boundary rather than a
silently mistyped object three layers in.
"""


# --------------------------------------------------------------------------
# Runners — a market bound to one of its own selections
# --------------------------------------------------------------------------


class _RunnerBase(BaseModel):
    """Shared configuration and identity derivation for every runner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @property
    def key_parts(self) -> tuple[str, ...]:
        """A stable textual identity, for use in a canonical natural key.

        An odds quote is identified partly by *what it prices*, so a runner
        has to contribute to an identifier. Deriving that from the runner's
        own serialized fields — rather than hand-writing a key per market —
        means a market that later gains a parameter cannot silently start
        colliding with itself: the new field joins the key automatically.

        Fields are sorted by name so the ordering does not depend on
        declaration order, and rendered in JSON mode so a `Decimal` line and a
        nested `Score` both become stable text rather than a repr that could
        change between Python versions.
        """
        dumped = self.model_dump(mode="json")
        return tuple(f"{name}={dumped[name]}" for name in sorted(dumped))


class MatchWinnerRunner(_RunnerBase):
    """One of the three outcomes on a Match Winner market."""

    market_type: Literal[MarketType.MATCH_WINNER] = MarketType.MATCH_WINNER
    selection: MatchWinnerSelection

    @property
    def market(self) -> MatchWinnerMarket:
        return MatchWinnerMarket()


class OverUnderRunner(_RunnerBase):
    """Over or under, on a specific total-goals line."""

    market_type: Literal[MarketType.OVER_UNDER] = MarketType.OVER_UNDER
    line: GoalLine
    selection: OverUnderSelection

    @property
    def market(self) -> OverUnderMarket:
        return OverUnderMarket(line=self.line)


class BothTeamsToScoreRunner(_RunnerBase):
    """Yes or no, on a Both Teams To Score market."""

    market_type: Literal[MarketType.BOTH_TEAMS_TO_SCORE] = MarketType.BOTH_TEAMS_TO_SCORE
    selection: BothTeamsToScoreSelection

    @property
    def market(self) -> BothTeamsToScoreMarket:
        return BothTeamsToScoreMarket()


class AsianHandicapRunner(_RunnerBase):
    """Home or away, on a specific handicap line."""

    market_type: Literal[MarketType.ASIAN_HANDICAP] = MarketType.ASIAN_HANDICAP
    line: HandicapLine
    selection: TeamSelection

    @property
    def market(self) -> AsianHandicapMarket:
        return AsianHandicapMarket(line=self.line)


class DrawNoBetRunner(_RunnerBase):
    """Home or away, with the draw voiding the stake."""

    market_type: Literal[MarketType.DRAW_NO_BET] = MarketType.DRAW_NO_BET
    selection: TeamSelection

    @property
    def market(self) -> DrawNoBetMarket:
        return DrawNoBetMarket()


class CorrectScoreRunner(_RunnerBase):
    """One exact scoreline on a Correct Score market."""

    market_type: Literal[MarketType.CORRECT_SCORE] = MarketType.CORRECT_SCORE
    selection: Score

    @property
    def market(self) -> CorrectScoreMarket:
        return CorrectScoreMarket()


Runner = Annotated[
    MatchWinnerRunner
    | OverUnderRunner
    | BothTeamsToScoreRunner
    | AsianHandicapRunner
    | DrawNoBetRunner
    | CorrectScoreRunner,
    Field(discriminator="market_type"),
]
"""A market bound to one of its own selections — the thing an odds quote prices.

Line-carrying runners hold the line directly rather than nesting a market
object, which keeps construction readable at the call sites that matter most
(adapter parse loops). The `market` property reconstructs the market view for
consumers that need to group runners — pricing removes overround per market,
not per runner.
"""


MARKET_IMPLEMENTATION_ORDER: tuple[MarketType, ...] = (
    MarketType.MATCH_WINNER,
    MarketType.OVER_UNDER,
    MarketType.BOTH_TEAMS_TO_SCORE,
    MarketType.ASIAN_HANDICAP,
    MarketType.DRAW_NO_BET,
    MarketType.CORRECT_SCORE,
)
"""The order markets are implemented in, exactly as fixed by ADR-0003.

Kept as data so the ordering can be asserted against the market definitions
in tests, rather than living only in prose that can drift from the code.
"""

V1_OVER_UNDER_LINE: Decimal = Decimal("2.50")
"""The only Over/Under line v1 prices (ADR-0003).

The most liquid total by a wide margin, and — being a half line — the one
with the simplest settlement. Other lines are representable from day one;
they are just not in the v1 pricing scope.
"""
