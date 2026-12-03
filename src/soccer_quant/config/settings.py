"""Layered application configuration.

Precedence, lowest to highest (matches docs/ARCHITECTURE.md §10):

    field defaults  <  configs/<environment>.yaml  <  .env file  <
    process environment variables  <  explicit keyword arguments to Settings()

Two things follow from that ordering, deliberately:

- YAML files (checked into the repo) hold non-secret, environment-specific
  defaults — e.g. which host a dev Postgres runs on. They are the right
  place for "this differs between dev and prod" values that are safe to
  commit.
- Secrets (database passwords, future API keys) must never be placed in a
  committed YAML file, because YAML sits below environment variables in
  precedence specifically so real secrets — injected via the environment or
  a `.env` file that is gitignored — always win over any placeholder value
  checked into version control, and so that no secret ever needs to be
  committed to be effective.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from soccer_quant.config.environment import Environment, resolve_environment
from soccer_quant.logging.config import LogFormat, LogLevel

_CONFIGS_DIR = Path(__file__).resolve().parents[3] / "configs"


class LoggingSettings(BaseModel):
    """Logging configuration, consumed by `soccer_quant.logging.configure_logging`."""

    level: LogLevel = "INFO"
    format: LogFormat = "console"


class DatabaseSettings(BaseModel):
    """Connection settings for the PostgreSQL metadata store (docs/ARCHITECTURE.md §5.5).

    Holds only metadata-store connectivity — model registry, experiment
    runs, dataset manifests. Match/odds-volume data lives in Parquet under
    `StorageSettings`, never here; see the storage-layer split rationale in
    docs/ARCHITECTURE.md §5.5.
    """

    host: str = "localhost"
    port: int = 5432
    name: str = "soccer_quant"
    user: str = "soccer_quant"
    # SecretStr rather than str: prevents the password from ever appearing
    # in a repr(), a traceback, or a structured log record emitted by
    # accident (e.g. a debug log that dumps `settings`) — it renders as
    # `**********` everywhere except an explicit `.get_secret_value()` call.
    password: SecretStr = SecretStr("")

    @property
    def dsn(self) -> str:
        """PostgreSQL connection string, with the secret revealed.

        Named distinctly from `password` (rather than overriding `__str__`)
        so that revealing the secret is always an explicit, greppable call
        site — never an accidental side effect of formatting or logging
        this object.
        """
        return (
            f"postgresql://{self.user}:{self.password.get_secret_value()}"
            f"@{self.host}:{self.port}/{self.name}"
        )


class StorageSettings(BaseModel):
    """Filesystem layout for the Parquet medallion zones (docs/ARCHITECTURE.md §5.5).

    `data_root` is the single configurable root; bronze/silver/gold are
    fixed subdirectories beneath it rather than independently configurable,
    because letting them be configured independently would allow a
    misconfiguration where the three zones live in unrelated locations —
    that's a foot-gun with no real benefit, since these three always move
    together (e.g. between a laptop and a data volume mount).
    """

    data_root: Path = Path("./data")

    @property
    def bronze_dir(self) -> Path:
        """Raw, immutable, vendor-shaped data. See docs/ARCHITECTURE.md §5.5."""
        return self.data_root / "bronze"

    @property
    def silver_dir(self) -> Path:
        """Curated, canonical-schema, validated data. See docs/ARCHITECTURE.md §5.5."""
        return self.data_root / "silver"

    @property
    def gold_dir(self) -> Path:
        """Point-in-time joined, model-ready feature tables. See docs/ARCHITECTURE.md §5.5."""
        return self.data_root / "gold"

    @property
    def quarantine_dir(self) -> Path:
        """Candidates that failed boundary validation. Not one of the three
        medallion zones, but kept alongside them under the same root for the
        same reason: it moves with bronze/silver/gold rather than drifting to
        an independently configured location."""
        return self.data_root / "quarantine"


class StakingSettings(BaseModel):
    """The default Kelly fraction, per ADR-0004.

    "The Kelly fraction is configuration, not code" (ARCHITECTURE.md §7.1)
    is one of that section's three structural, non-negotiable properties —
    tuning it must never require a redeploy. `risk.staking.default_policy`
    is the sole consumer, resolving this into a `FractionalKelly` instance;
    nothing here computes a stake itself.

    25% is the same figure in every environment today (ADR-0004's default,
    "a starting point, not a conclusion" to be revisited against live
    calibration data), so it is not yet overridden per `configs/*.yaml` the
    way `logging.level` is — unlike that field, there is no environment-
    specific value to set until live calibration exists. Overriding it
    remains one `SOCCER_QUANT_STAKING__KELLY_FRACTION` environment variable
    away, without editing this default.
    """

    kelly_fraction: float = Field(default=0.25, gt=0.0, le=1.0)


class MonitoringSettings(BaseModel):
    """Per-dataset freshness thresholds and per-metric drift tolerances
    (Milestone 15) -- what "stale" and "drifting" mean is configuration,
    the same non-negotiable property `StakingSettings`' own docstring
    names for the Kelly fraction, applied here to
    `monitoring.freshness.check_all`'s `max_age_by_dataset` and
    `monitoring.drift.detect_drift_all`'s `thresholds`.

    Both empty by default, for the same reason: dataset names
    (`data.storage.ports.DatasetVersion.dataset_name`) and metric names
    (`experiment.ports.ExperimentRun.metrics`' own free-text keys) are
    both assigned by their producing pipeline/model, so there is no fixed
    catalog either field could sensibly default ahead of a real
    deployment's actual datasets and models -- unlike the Kelly fraction,
    which has one sound default (ADR-0004) independent of what is
    deployed where. An environment turns a check on by adding one entry
    to `configs/<environment>.yaml`'s `monitoring.freshness_max_age`/
    `monitoring.drift_thresholds`, or via
    `SOCCER_QUANT_MONITORING__FRESHNESS_MAX_AGE`/
    `SOCCER_QUANT_MONITORING__DRIFT_THRESHOLDS`.
    """

    freshness_max_age: dict[str, timedelta] = Field(default_factory=dict)
    drift_thresholds: dict[str, float] = Field(default_factory=dict)
    """Maximum tolerated `abs(delta)` per metric name (e.g.
    `{"brier_score": 0.05}`) before `monitoring.drift.detect_drift_all`
    reports that metric as drifting."""


class Settings(BaseSettings):
    """Root application configuration, assembled from the layered sources above."""

    environment: Environment = Field(default_factory=resolve_environment)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    staking: StakingSettings = Field(default_factory=StakingSettings)
    monitoring: MonitoringSettings = Field(default_factory=MonitoringSettings)
    api_football_key: SecretStr | None = None
    odds_api_key: SecretStr | None = None
    """Personal The Odds API key (`SOCCER_QUANT_ODDS_API_KEY`) for the live board."""
    """Personal API-Football key (`SOCCER_QUANT_API_FOOTBALL_KEY`) for
    `research.team_news`. Optional: everything else runs without it."""

    model_config = SettingsConfigDict(
        env_prefix="SOCCER_QUANT_",
        # Lets `SOCCER_QUANT_DATABASE__PASSWORD` set `database.password`,
        # so environment variables can reach nested settings without a
        # bespoke mapping for every field.
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Insert the YAML source and establish the precedence order.

        pydantic-settings resolves sources in the order returned here, with
        *earlier* entries taking precedence over later ones. The YAML source
        is placed below `dotenv_settings` and `env_settings` so that a
        committed `configs/<env>.yaml` value can always be overridden
        locally without editing a tracked file, per the module docstring.
        """
        yaml_settings = YamlConfigSettingsSource(
            settings_cls,
            yaml_file=_CONFIGS_DIR / f"{resolve_environment().value}.yaml",
        )
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            yaml_settings,
            file_secret_settings,
        )


def load_settings() -> Settings:
    """Build a fresh `Settings` from all configured sources.

    Deliberately uncached (unlike a typical `get_settings()` singleton
    pattern): this platform's test suite exercises multiple environments
    and env-var overrides within a single process, and a cached singleton
    would leak configuration from one test into the next. Call sites that
    want to avoid rebuilding `Settings` repeatedly should hold onto the
    instance themselves, scoped to their own lifetime (e.g. once per CLI
    invocation), rather than relying on a process-global cache here.
    """
    return Settings()
