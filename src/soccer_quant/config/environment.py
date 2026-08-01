"""The `Environment` enum and the logic for resolving which one is active.

Resolving the active environment is pulled out of `settings.py` into its own
tiny module because it has to run *before* a `Settings` instance can be
constructed — it picks which YAML file `Settings` loads (see
docs/ARCHITECTURE.md §10: "code defaults -> YAML per environment ->
environment variables"). Folding that resolution into `Settings` itself
would create a chicken-and-egg problem: the object meant to tell you the
environment would need to already know it in order to load correctly.
"""

from __future__ import annotations

import os
from enum import StrEnum

_ENVIRONMENT_ENV_VAR = "SOCCER_QUANT_ENVIRONMENT"


class Environment(StrEnum):
    """Deployment environment. Selects which `configs/<env>.yaml` is loaded."""

    DEV = "dev"
    TEST = "test"
    PROD = "prod"


def resolve_environment() -> Environment:
    """Determine the active environment from `SOCCER_QUANT_ENVIRONMENT`.

    Deliberately reads the raw environment variable directly, rather than
    going through the `Settings`/`pydantic-settings` machinery that every
    other config value uses — this function's whole job is to run *before*
    that machinery can be assembled (see module docstring).

    Defaults to `Environment.DEV`: an unset environment variable should fail
    safe into the least-privileged, least-destructive setting (e.g. never
    silently pointing at a production database because a var was forgotten
    when running locally), not toward `PROD`.

    Raises:
        ValueError: if `SOCCER_QUANT_ENVIRONMENT` is set but not one of the
            recognized values — an unrecognized environment name is far
            more likely a typo than an intentional new environment, and
            silently falling back to a default would hide that typo.
    """
    raw_value = os.environ.get(_ENVIRONMENT_ENV_VAR)
    if raw_value is None:
        return Environment.DEV
    try:
        return Environment(raw_value.lower())
    except ValueError as exc:
        valid = ", ".join(member.value for member in Environment)
        raise ValueError(
            f"Invalid {_ENVIRONMENT_ENV_VAR}={raw_value!r}; expected one of: {valid}"
        ) from exc
