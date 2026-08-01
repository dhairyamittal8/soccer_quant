"""Tests for soccer_quant.config.settings.

Covers the two properties the whole layered-config design in
docs/ARCHITECTURE.md §10 exists to guarantee: the right per-environment
YAML gets picked up, and an environment variable always wins over it. Also
covers the secret-handling behavior of DatabaseSettings, since a password
that leaks into a log or repr is a real security failure, not just a style
nit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from soccer_quant.config.settings import DatabaseSettings, Settings, StorageSettings


@pytest.fixture(autouse=True)
def _test_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin every test in this module to the `test` environment/config.

    Without this, `resolve_environment()` would fall back to `dev` (or pick
    up whatever a developer's shell happens to have set), making these
    tests depend on ambient state outside the test itself.
    """
    monkeypatch.setenv("SOCCER_QUANT_ENVIRONMENT", "test")


def test_loads_the_yaml_for_the_active_environment() -> None:
    settings = Settings()

    # These values come from configs/test.yaml, not the field defaults —
    # proves the YAML source is actually being read.
    assert settings.logging.level == "WARNING"
    assert settings.storage.data_root == Path("./data/test")
    assert settings.database.name == "soccer_quant_test"


def test_env_var_overrides_yaml_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOCCER_QUANT_LOGGING__LEVEL", "ERROR")

    settings = Settings()

    assert settings.logging.level == "ERROR"


def test_env_var_overrides_nested_database_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOCCER_QUANT_DATABASE__PASSWORD", "s3cret-from-env")

    settings = Settings()

    assert settings.database.password.get_secret_value() == "s3cret-from-env"


def test_unknown_top_level_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(this_field_does_not_exist="x")  # type: ignore[call-arg]


class TestDatabaseSettings:
    def test_dsn_includes_the_real_password(self) -> None:
        db = DatabaseSettings(
            host="db.internal",
            port=5433,
            name="soccer_quant",
            user="svc",
            password=SecretStr("s3cret"),
        )

        assert db.dsn == "postgresql://svc:s3cret@db.internal:5433/soccer_quant"

    def test_repr_masks_the_password(self) -> None:
        db = DatabaseSettings(password=SecretStr("s3cret"))

        assert "s3cret" not in repr(db)
        assert "s3cret" not in str(db)


class TestStorageSettings:
    def test_zone_paths_derive_from_data_root(self) -> None:
        storage = StorageSettings(data_root=Path("/var/data/soccer_quant"))

        assert storage.bronze_dir == Path("/var/data/soccer_quant/bronze")
        assert storage.silver_dir == Path("/var/data/soccer_quant/silver")
        assert storage.gold_dir == Path("/var/data/soccer_quant/gold")
