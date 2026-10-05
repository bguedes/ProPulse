"""The careers fetcher's settings, ``careers.toml``: strict loading and validation at boot (8.2).

It holds the request discipline's tunables only (ADR-0010): the per-host cap per run, the
minimum spacing between two requests to one host, the timeout, the largest body read and how
long a sitemap stays fresh in the cache; and the board probe's caps (story 8.6a, ADR-0010 as
amended 2026-10-04): how many digest companies one night probes, how many slugs each, and how
many probe requests one public ATS API host receives, never above the per-host cap; and when a
clear match confirms itself (story 9.3, ADR-0010 as amended 2026-10-05): the switch, the least
similarity (0.70 to 1.00) and the least margin over the runner-up. The hosts
are never written here: they derive from the employer registry. Loading fails on the first
problem with a :class:`CareersConfigError`, a :class:`ModelConfigError` so boot exits 5 on it
too, whose one-line message names the key and the fix.
"""

import tomllib
from pathlib import Path
from typing import Annotated, Final

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from propulse.config.providers import ModelConfigError
from propulse.domain.clear_match import DEFAULT_MARGIN, DEFAULT_SIMILARITY, ClearMatchRule

DEFAULT_CAREERS_PATH: Final = Path(__file__).with_name("careers.toml")
MIN_INTERVAL_FLOOR: Final = 1.0
"""ADR-0010: at least a second between two requests to one host."""
MAX_INTERVAL_SECONDS: Final = 60.0
MAX_REQUESTS_PER_HOST: Final = 10_000
MAX_TIMEOUT_SECONDS: Final = 120.0
MAX_BODY_BYTES: Final = 100_000_000
MAX_SITEMAP_TTL_HOURS: Final = 24 * 7
MAX_PROBE_COMPANIES: Final = 100
MAX_SLUGS_PER_COMPANY: Final = 3
"""The slugs one company name yields at most: joined, hyphenated, its first significant token."""
DEFAULT_PROBE_COMPANIES: Final = 15
DEFAULT_PROBE_REQUESTS: Final = 40
MIN_PROBE_REQUESTS: Final = 2
"""A probe's first contact with a host costs two requests: its ``robots.txt`` and the list."""
DEFAULT_OFFER_WINDOW_DAYS: Final = 60
MAX_OFFER_WINDOW_DAYS: Final = 365
DEFAULT_PROBE_INTERVAL_HOURS: Final = 12
MAX_PROBE_INTERVAL_HOURS: Final = 24 * 7
DEFAULT_PROBE_SECONDS: Final = 300
MAX_PROBE_SECONDS: Final = 3600
MAX_DENYLIST_ENTRIES: Final = 500
MIN_AUTO_CONFIRM_SIMILARITY: Final = 0.70
"""ADR-0010 as amended 2026-10-05: a clear match is never below 0.70."""
MAX_AUTO_CONFIRM: Final = 1.0
DEFAULT_AUTO_CONFIRM_SIMILARITY: Final = float(DEFAULT_SIMILARITY)
DEFAULT_AUTO_CONFIRM_MARGIN: Final = float(DEFAULT_MARGIN)
DEFAULT_DENYLIST: Final = (
    "jobgether",
    "jooble",
    "talent.com",
    "neuvoo",
    "jobted",
    "jobijoba",
    "jobleads",
    "remotive",
    "crossover",
    "toptal",
    "braintrust",
    "free-work",
    "randstad",
    "adecco",
    "manpower",
    "manpowergroup",
    "hays",
    "michael page",
    "page personnel",
    "page group",
    "robert half",
    "robert walters",
    "expectra",
    "proman",
    "synergie",
    "kelly services",
    "linkedin",
    "indeed",
    "glassdoor",
    "monster",
    "apec",
    "hellowork",
    "jobteaser",
    "otta",
    "stepstone",
    "welcome to the jungle",
)
"""Aggregators, staffing firms and job boards: the whole name, or its first words."""
DEFAULT_DENYLIST_EXACT: Final = ("spring", "turing", "talent", "malt")
"""Names too common to match by their first words: only the whole name is refused."""
PROBE_CAP_ABOVE_HOST_CAP: Final = (
    "max_probe_requests_per_host: must not exceed max_requests_per_host, the cap every "
    "request to one host counts against: lower it"
)
PROBE_CAP_TOO_SMALL: Final = (
    "must be at least 2: a probe's first contact with a host costs its robots.txt and the list"
)


class CareersConfigError(ModelConfigError):
    """``careers.toml`` is not valid; the message names the key and the fix."""


class CareersConfig(BaseModel):
    """The validated fetcher settings.

    Attributes:
        max_requests_per_host: Requests one run may send to one host, ``robots.txt`` included.
        min_interval_seconds: The least time between two requests to one host, at least 1 s; a
            larger ``Crawl-delay`` in the host's ``robots.txt`` wins.
        timeout_seconds: One request's timeout.
        max_body_bytes: The largest body read; a larger one is ``too_large``.
        sitemap_ttl_hours: How long a cached sitemap is served without a request.
        max_probe_companies_per_run: Digest companies one probe run may probe (story 8.6a).
        max_slugs_per_company: Slugs probed per company, 1 to 3.
        max_probe_requests_per_host: Probe requests one run may send to one public ATS API host,
            ``robots.txt`` included; at least 2, at most ``max_requests_per_host``.
        probe_offer_window_days: Only companies with an offer stored within this many days
            are probed.
        probe_interval_hours: The least time between two probe runs, kept across restarts.
        max_probe_seconds: A probe run's wall-clock cap; it stops between two tries.
        probe_denylist: Company names never probed, matched as the whole name or its first
            words, once normalised.
        probe_denylist_exact: Company names never probed, matched as the whole name only.
        auto_confirm: Whether a clear match confirms itself automatically (story 9.3); off
            when the key is absent, on in the shipped file.
        auto_confirm_similarity: The least similarity of a clear match's top candidate, 0.70 to
            1.00, compared exactly.
        auto_confirm_margin: The least gap between it and the runner-up, above 0 to 1.00.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_requests_per_host: Annotated[StrictInt, Field(ge=1, le=MAX_REQUESTS_PER_HOST)]
    min_interval_seconds: Annotated[
        float, Field(strict=True, ge=MIN_INTERVAL_FLOOR, le=MAX_INTERVAL_SECONDS)
    ]
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=MAX_TIMEOUT_SECONDS)]
    max_body_bytes: Annotated[StrictInt, Field(ge=1, le=MAX_BODY_BYTES)]
    sitemap_ttl_hours: Annotated[StrictInt, Field(ge=1, le=MAX_SITEMAP_TTL_HOURS)]
    max_probe_companies_per_run: Annotated[StrictInt, Field(ge=0, le=MAX_PROBE_COMPANIES)] = (
        DEFAULT_PROBE_COMPANIES
    )
    max_slugs_per_company: Annotated[StrictInt, Field(ge=1, le=MAX_SLUGS_PER_COMPANY)] = (
        MAX_SLUGS_PER_COMPANY
    )
    max_probe_requests_per_host: Annotated[StrictInt, Field(le=MAX_REQUESTS_PER_HOST)] = (
        DEFAULT_PROBE_REQUESTS
    )
    probe_offer_window_days: Annotated[StrictInt, Field(ge=1, le=MAX_OFFER_WINDOW_DAYS)] = (
        DEFAULT_OFFER_WINDOW_DAYS
    )
    probe_interval_hours: Annotated[StrictInt, Field(ge=1, le=MAX_PROBE_INTERVAL_HOURS)] = (
        DEFAULT_PROBE_INTERVAL_HOURS
    )
    max_probe_seconds: Annotated[StrictInt, Field(ge=10, le=MAX_PROBE_SECONDS)] = (
        DEFAULT_PROBE_SECONDS
    )
    probe_denylist: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=200)], ...],
        Field(max_length=MAX_DENYLIST_ENTRIES),
    ] = DEFAULT_DENYLIST
    probe_denylist_exact: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=200)], ...],
        Field(max_length=MAX_DENYLIST_ENTRIES),
    ] = DEFAULT_DENYLIST_EXACT
    auto_confirm: StrictBool = False
    auto_confirm_similarity: Annotated[
        float, Field(strict=True, ge=MIN_AUTO_CONFIRM_SIMILARITY, le=MAX_AUTO_CONFIRM)
    ] = DEFAULT_AUTO_CONFIRM_SIMILARITY
    auto_confirm_margin: Annotated[float, Field(strict=True, gt=0, le=MAX_AUTO_CONFIRM)] = (
        DEFAULT_AUTO_CONFIRM_MARGIN
    )

    @field_validator("max_probe_requests_per_host")
    @classmethod
    def _probe_cap_floor(cls, value: int) -> int:
        if value < MIN_PROBE_REQUESTS:
            raise ValueError(PROBE_CAP_TOO_SMALL)
        return value

    @model_validator(mode="after")
    def _probes_within_the_host_cap(self) -> "CareersConfig":
        """A probe cap written in the file must fit the per-host cap; the default is clamped."""
        written = "max_probe_requests_per_host" in self.model_fields_set
        if written and self.max_probe_requests_per_host > self.max_requests_per_host:
            raise ValueError(PROBE_CAP_ABOVE_HOST_CAP)
        return self

    @property
    def clear_match_rule(self) -> ClearMatchRule | None:
        """The clear-match thresholds, held exactly; ``None`` when ``auto_confirm`` is off."""
        if not self.auto_confirm:
            return None
        return ClearMatchRule.of(self.auto_confirm_similarity, self.auto_confirm_margin)

    @property
    def probe_requests_per_host(self) -> int:
        """The probe cap in force: ``max_probe_requests_per_host``, never above the host cap."""
        return min(self.max_probe_requests_per_host, self.max_requests_per_host)


def _fail(path: Path, message: str) -> CareersConfigError:
    return CareersConfigError(f"{path.name}: {message}")


def _read(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as err:
        raise _fail(path, f"could not be read ({type(err).__name__}): restore the file") from None
    except tomllib.TOMLDecodeError:
        raise _fail(path, "is not valid TOML: fix its syntax") from None
    except UnicodeDecodeError:
        raise _fail(path, "is not UTF-8 text: save it as UTF-8") from None


def load_careers_config(path: Path = DEFAULT_CAREERS_PATH) -> CareersConfig:
    """Read and validate ``careers.toml``.

    Args:
        path: The settings file; the one shipped next to this module by default.

    Returns:
        The validated settings.

    Raises:
        CareersConfigError: The file is unreadable or invalid; the message names the key.
    """
    document = _read(path)
    unknown = sorted(set(document) - set(CareersConfig.model_fields))
    if unknown:
        raise _fail(path, f"unknown key {unknown[0]!r}: remove it")
    try:
        return CareersConfig.model_validate(document)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        problem = "is required" if first["type"] == "missing" else "is not valid"
        message = str(first["msg"]).removeprefix("Value error, ")
        if first["loc"]:
            key = str(first["loc"][0])
        else:  # a check across keys names its key first: "key: why"
            key, _, message = message.partition(": ")
        raise _fail(path, f"key {key!r} {problem}: {message}") from None
