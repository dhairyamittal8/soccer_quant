"""ArbForge configuration, nested into the root `Settings` as `settings.arbforge`.

Every value can be overridden from `.env` or the process environment with the
`SOCCER_QUANT_ARBFORGE__` prefix, for example
`SOCCER_QUANT_ARBFORGE__ODDS_API_KEY`, which is the only secret here.

The Odds API host is a module constant, not a setting. CLAUDE.md allows
ArbForge to talk to exactly one odds host, and making that host configurable
would make the rule bypassable by an environment variable.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import BaseModel, Field, SecretStr, model_validator

ODDS_API_BASE_URL = "https://api.the-odds-api.com/v4"
"""The only odds host ArbForge may call (CLAUDE.md hard rule 7)."""

DEFAULT_SPORTS: tuple[str, ...] = (
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_germany_bundesliga",
    "soccer_italy_serie_a",
    "soccer_france_ligue_one",
    "soccer_uefa_champs_league",
)

DEFAULT_BETTABLE_BOOKS: tuple[str, ...] = (
    "draftkings",
    "fanduel",
    "betmgm",
    "williamhill_us",
    "betrivers",
    "fanatics",
)
"""US books (the user's chosen region). These are the books a flagged paper
bet may be "placed" at."""

DEFAULT_SHARP_BOOKS: tuple[str, ...] = ("pinnacle",)
"""Reference-only books for the no-vig consensus. Never flagged as places to
bet. Pinnacle is outside the `us` region, so it is requested by key."""

_MAX_BOOKS_PER_CREDIT = 10


class ArbForgeSettings(BaseModel):
    """Bankroll, sizing, scanning, and fetch-budget configuration."""

    odds_api_key: SecretStr = SecretStr("")
    """The Odds API key. Comes from `.env` only. Never logged; `SecretStr`
    renders as `**********`."""

    db_path: Path = Path("./data/arbforge.sqlite3")
    """The SQLite store. `/data/` is gitignored."""

    sports: tuple[str, ...] = DEFAULT_SPORTS
    markets: tuple[str, ...] = ("h2h", "totals")
    """Odds API markets per sweep. Add "btts" (both teams to score) for
    scanner + settlement support. Each market costs credits on every sweep."""
    bettable_books: tuple[str, ...] = DEFAULT_BETTABLE_BOOKS
    sharp_books: tuple[str, ...] = DEFAULT_SHARP_BOOKS

    bankroll: Decimal = Field(default=Decimal("100"), gt=Decimal("0"))
    kelly_fraction: float = Field(default=0.25, gt=0.0, le=1.0)
    max_bet_fraction: float = Field(default=0.05, gt=0.0, le=1.0)
    """Hard cap on any single stake (each arb leg included), as a fraction of
    bankroll."""
    max_fixture_fraction: float = Field(default=0.10, gt=0.0, le=1.0)
    """Cap on combined +EV stake on one fixture (all markets, including bets
    already open in the ledger), as a fraction of bankroll. Same-fixture
    bets are one pool of risk (`risk.gate.FixtureCorrelationLimit`'s rule).
    Arbs are hedged and excluded."""
    max_open_fraction: float = Field(default=0.50, gt=0.0, le=1.0)
    """Cap on total open (unsettled) +EV stake across all fixtures at once, as
    a fraction of bankroll. A whole Saturday of simultaneous bets can't put
    the bankroll at risk all at once."""
    arb_max_fraction: float = Field(default=0.10, gt=0.0, le=1.0)
    """Cap on the total outlay across all legs of one arb."""
    drawdown_halt_fraction: float = Field(default=0.30, gt=0.0, le=1.0)
    """Circuit breaker: while the paper bankroll is more than this fraction
    below its peak (start + settled P&L, running max), new +EV flags are
    still logged but staked at 0, so their CLV keeps being measured without
    compounding a losing streak. Hedged arbs are unaffected. See
    `sizing.breaker`."""
    drawdown_halt_days: int = Field(default=14, ge=1)
    """How long a halt lasts before the peak resets and staking resumes."""
    min_bet: Decimal = Field(default=Decimal("1.00"), gt=Decimal("0"))
    stake_step: Decimal = Field(default=Decimal("0.50"), gt=Decimal("0"))

    commissions: dict[str, float] = Field(
        default_factory=lambda: {
            "betfair_ex_uk": 0.05,
            "betfair_ex_eu": 0.05,
            "betfair_ex_au": 0.05,
            "matchbook": 0.02,
            "smarkets": 0.02,
        }
    )
    """Commission on net winnings per exchange book. Only relevant if an
    exchange is in `bettable_books`: its quoted odds are converted to
    effective odds `1 + (1-c)(d-1)` (`oddsmath.commission_adjusted`)
    before any arb or EV maths, so commission can't manufacture an edge."""

    min_ev: float = Field(default=0.02, ge=0.0)
    """Minimum expected value per unit staked before a +EV bet is flagged."""
    min_arb_margin: float = Field(default=0.005, ge=0.0)
    palpable_deviation: float = Field(default=0.30, gt=0.0, lt=1.0)
    """A leg whose implied probability is this much (relative) below the
    median of all books' implied probabilities for that outcome is treated
    as a likely palpable error. Books void those bets, so it is logged as
    `suspect` with stake 0."""
    max_plausible_ev: float = Field(default=0.25, gt=0.0)
    """+EV above this is far more likely a stale or erroneous price than a
    real edge, so it is flagged `suspect` and logged with stake 0."""
    """Minimum guaranteed return (`1/S - 1`) before an arb is flagged."""
    min_consensus_books: int = Field(default=3, ge=1)
    """Books needed for the fallback consensus when no sharp book quotes the
    market."""
    max_quote_age_minutes: int = Field(default=30, ge=1)
    closing_lead_minutes: int = Field(default=5, ge=1, le=180)
    """How long before a kickoff cluster the closing sweep is due. It must be
    longer than the interval between `fetcher tick` runs, or a run can miss
    the window: 5 for a 5-minute cron, 65 for an hourly scheduled run."""

    min_credits_reserve: int = Field(default=50, ge=0)
    """Refuse further odds calls once `x-requests-remaining` drops below this."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_bet % self.stake_step != 0:
            raise ValueError("min_bet must be a multiple of stake_step")
        if any(not 0.0 <= c < 1.0 for c in self.commissions.values()):
            raise ValueError("commissions must be in [0, 1)")
        if set(self.bettable_books) & set(self.sharp_books):
            raise ValueError("a book cannot be both bettable and sharp-reference-only")
        return self

    @property
    def all_books(self) -> tuple[str, ...]:
        return (*self.bettable_books, *self.sharp_books)

    @property
    def book_groups(self) -> int:
        """Credit multiplier from the `bookmakers=` parameter: every 10 books
        count as one region."""
        return -(-len(self.all_books) // _MAX_BOOKS_PER_CREDIT)

    @property
    def credits_per_sweep(self) -> int:
        """Estimated credits for one `/odds` call per sport."""
        return len(self.sports) * len(self.markets) * self.book_groups

    @property
    def max_stake(self) -> Decimal:
        return Decimal(str(self.max_bet_fraction)) * self.bankroll
