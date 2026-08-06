"""The exception hierarchy every layer raises and catches.

One root (`SoccerQuantError`) so that an application entry point can
distinguish "this system failed in a way it understands" from "something
unexpected escaped," which are different operational situations: the first
is a handled failure mode worth logging with context and continuing past,
the second is a bug worth failing loudly on.

Below the root the hierarchy is grouped by *the layer that raises it*, not
by severity. That grouping is what lets a caller say "any provider problem
degrades this provider's contribution but must not fail the run"
(docs/ARCHITECTURE.md §5, and the failure-isolation principle in the data
layer design) with a single `except ProviderError`, without enumerating
every specific failure a vendor can produce.

Deliberately *not* in this hierarchy: schema validation failures at the
ingestion boundary. Those are not exceptional — a provider serving a
malformed row is an expected, recurring, countable event, and the system's
response is to quarantine the record and carry on, not to unwind the stack.
They are modelled as values in `soccer_quant.data.validation`, per
docs/ARCHITECTURE.md §5.3.1.

Every class below has an identified raiser, in this module or documented on
the Protocol it belongs to (see `data/providers/ports.py` and
`data/storage/ports.py`) — even where the concrete implementation that will
actually raise it does not exist yet. A class with no plausible raiser is not
kept "for completeness": an earlier version of this module had a `SchemaError`
for malformed *entity definitions* (e.g. a `natural_key()` referencing a field
that does not exist), removed on review because that failure is already a
plain `AttributeError`, surfacing immediately in the first test written
against the broken entity — there was no code path that could construct the
richer error the class promised, and keeping it would have meant carrying an
untested, unreachable branch of the hierarchy.
"""

from __future__ import annotations


class SoccerQuantError(Exception):
    """Base class for every error this system raises deliberately."""


class ConfigurationError(SoccerQuantError):
    """Configuration is missing, malformed, or internally inconsistent.

    Raised at startup rather than at point of use wherever possible: a
    pipeline that runs for twenty minutes and then dies because a config
    value was wrong has wasted twenty minutes and, worse, may have written
    partial output.
    """


class DomainError(SoccerQuantError):
    """A domain rule was violated when constructing or combining values.

    Distinct from a validation failure at the ingestion boundary: this is
    raised when *our own* code attempts something the domain forbids — for
    example, pairing an Over/Under selection with a Both Teams To Score
    market. That is a bug in the caller, not bad data from a vendor.
    """


# --------------------------------------------------------------------------
# Provider layer
# --------------------------------------------------------------------------


class ProviderError(SoccerQuantError):
    """Base for every failure originating in a data provider adapter.

    Catchable as one group on purpose: the pipeline's contract is that one
    provider failing degrades that provider's contribution and marks the
    affected data stale, rather than failing the whole run. Callers
    implementing that policy should catch this class, not its subclasses.
    """

    def __init__(self, message: str, *, provider_id: str | None = None) -> None:
        super().__init__(message)
        self.provider_id = provider_id


class ProviderFetchError(ProviderError):
    """The provider could not be reached, or returned a transport-level error.

    Network failures, timeouts, 5xx responses, and truncated payloads. These
    are the retryable class of provider failure — the request was well-formed
    and may succeed later.
    """


class ProviderParseError(ProviderError):
    """The provider responded, but its payload could not be interpreted.

    Almost always upstream schema drift: a scraped page's layout changed, or
    a CSV gained/lost a column. Distinguished from `ProviderFetchError`
    because it is *not* retryable — retrying a payload we cannot parse just
    produces the same unparseable payload — and because it is the signal that
    an adapter needs maintenance, which is the main long-run cost of free
    data sources.
    """


class RateLimitError(ProviderError):
    """The provider's rate limit was hit, or would be hit by proceeding.

    Carries `retry_after_seconds` when the provider tells us how long to
    wait, so backoff can honour the provider's own guidance instead of
    guessing — guessing is how a temporary limit becomes a ban.
    """

    def __init__(
        self,
        message: str,
        *,
        provider_id: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message, provider_id=provider_id)
        self.retry_after_seconds = retry_after_seconds


class ProviderUnavailableError(ProviderError):
    """The provider is deliberately disabled, or not permitted in this context.

    Covers a provider switched off by feature flag and one blocked by its
    compliance flag. Separate from `ProviderFetchError` because nothing is
    wrong: the system is behaving as configured, and retrying or alerting
    would be noise.
    """


# --------------------------------------------------------------------------
# Storage layer
# --------------------------------------------------------------------------


class StorageError(SoccerQuantError):
    """Base for every failure originating in the storage layer."""


class RecordNotFoundError(StorageError):
    """A record was requested by an identifier that has no stored record.

    An explicit exception rather than a `None` return for the lookups that
    are *expected* to succeed, so that a missing record surfaces at the point
    of the failed lookup rather than as an `AttributeError` three frames
    later. Lookups where absence is a normal outcome return `None` instead
    and do not raise this.
    """


class ImmutabilityError(StorageError):
    """An attempt was made to modify or delete data that is append-only.

    Bronze payloads, published dataset versions, and registered model
    artifacts are immutable once written (docs/ARCHITECTURE.md §2). Enforcing
    that with an exception rather than a convention matters because the whole
    audit and reproducibility story rests on it: if a Bronze payload can be
    edited, no historical claim the system makes is verifiable.
    """


class DatasetVersionError(StorageError):
    """A dataset version is missing, ambiguous, or was resolved unsafely.

    Raised in particular when a run requests "latest" where an exact pinned
    version is required. A backtest silently reading whatever data happens to
    be current is not reproducible, and the failure is invisible in its
    output — so it is made loud here instead.
    """


class ExperimentRunError(StorageError):
    """A requested experiment run is missing.

    Raised by `ExperimentTracker.require()`, the variant for callers (a
    registry entry resolving its own provenance) that cannot proceed without
    the run it points at actually existing.
    """


class ModelRegistryError(StorageError):
    """A requested model version is not registered.

    Raised by `ModelRegistry.require()`, mirroring `DatasetVersionError`'s
    role for datasets: a component that needs a pinned, reproducible model
    (rather than "whatever `latest()` returns today") must fail loudly if
    that model_version does not exist, not proceed against nothing.
    """
