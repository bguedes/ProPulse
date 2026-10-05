"""Where the visible form driver may go: the employer-ATS form hosts, declared in code (story 6.2).

ADR-0008 scopes the driver to five applicant tracking systems: Greenhouse, Lever, Ashby,
SmartRecruiters and Workday. This module names their **form hosts**, exactly, not their
registrable domains: the API, marketing and help subdomains of the same vendors carry no
application form and are refused (decision 6). Workday is admitted by two patterns, a tenant's
career site (``<tenant>.wd<N>.myworkdayjobs.com``) and the shared recruiting host
(``wd<N>.myworkdaysite.com``), because its tenants cannot be listed.

:func:`form_host_verdict` takes nothing but a scheme, a host and a port. It reads no registry,
no file, no setting and no environment variable, so an entry accepted in the app or written in
``config/employers.toml`` can never widen it (ADR-0010 amendment, 2026-10-04). It asks the shared
job-board denylist first, so LinkedIn and every other board is refused by name. ``join.com``,
Personio, careers sites and the careers fetcher's API hosts are never admitted, although
:mod:`propulse.domain.ats` knows some of them.

:data:`KNOWN_IDENTITY_HOSTS` names the sign-in providers a form may hand over to, so that a
landing on one is reported ``login_required`` rather than ``host_refused``; none is ever
admitted. Nothing here fetches.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final

from propulse.domain.ats import AtsType
from propulse.domain.hosts import is_on
from propulse.domain.job_boards import job_board_of

HTTPS: Final = "https"
HTTPS_PORT: Final = 443

FORM_HOSTS: Final[Mapping[str, AtsType]] = {
    "boards.greenhouse.io": AtsType.GREENHOUSE,
    "job-boards.greenhouse.io": AtsType.GREENHOUSE,
    "boards.eu.greenhouse.io": AtsType.GREENHOUSE,
    "job-boards.eu.greenhouse.io": AtsType.GREENHOUSE,
    "jobs.lever.co": AtsType.LEVER,
    "jobs.eu.lever.co": AtsType.LEVER,
    "jobs.ashbyhq.com": AtsType.ASHBY,
    "jobs.smartrecruiters.com": AtsType.SMARTRECRUITERS,
}
"""The exact form hosts of four families. Greenhouse's embedded form (``/embed/job_app``) is on
``boards.greenhouse.io``."""

WORKDAY_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"^[a-z0-9-]+\.wd[0-9]{1,3}\.myworkdayjobs\.com$"),
    re.compile(r"^wd[0-9]{1,3}\.myworkdaysite\.com$"),
)
"""Workday: a tenant's career site, and the shared recruiting host."""

FORM_FAMILIES: Final = frozenset(
    {
        AtsType.GREENHOUSE,
        AtsType.LEVER,
        AtsType.ASHBY,
        AtsType.SMARTRECRUITERS,
        AtsType.WORKDAY,
    }
)
"""ADR-0008's five families; ``join``, ``personio`` and ``unknown`` are never admitted."""

KNOWN_IDENTITY_HOSTS: Final = frozenset(
    {
        "accounts.google.com",
        "login.microsoftonline.com",
        "login.live.com",
        "login.microsoft.com",
        "appleid.apple.com",
    }
)
"""Sign-in providers named exactly; a landing on one is ``login_required``, never admitted."""
IDENTITY_DOMAINS: Final = (
    "okta.com",
    "auth0.com",
    "onelogin.com",
    "b2clogin.com",
    "ciamlogin.com",
    "amazoncognito.com",
    "pingone.com",
    "pingidentity.com",
)
"""Sign-in providers whose tenants live under a subdomain (``acme.okta.com``)."""


@unique
class FormHostVerdictKind(StrEnum):
    """What the allowlist says of an origin."""

    JOB_BOARD = "job_board"
    """A job board, refused by name; checked first."""
    ADMITTED = "admitted"
    REFUSED = "refused"


@dataclass(frozen=True)
class FormHostVerdict:
    """The allowlist's verdict on one origin; ``job_board`` names the board when it is one."""

    kind: FormHostVerdictKind
    job_board: str | None = None

    @property
    def admitted(self) -> bool:
        """Whether the driver may open the origin."""
        return self.kind is FormHostVerdictKind.ADMITTED


def _normalised(host: str) -> str:
    return host.strip().rstrip(".").casefold()


def form_family_of(host: str) -> AtsType | None:
    """The ATS family whose form host ``host`` is, or ``None`` when it is none of them.

    Args:
        host: An IDNA-normalised host; matched exactly, case-folded, a trailing dot ignored.
    """
    normalised = _normalised(host)
    family = FORM_HOSTS.get(normalised)
    if family is not None:
        return family
    if any(pattern.fullmatch(normalised) for pattern in WORKDAY_PATTERNS):
        return AtsType.WORKDAY
    return None


def is_identity_host(host: str) -> bool:
    """Whether ``host`` is a known sign-in provider (never admitted)."""
    normalised = _normalised(host)
    return normalised in KNOWN_IDENTITY_HOSTS or any(
        is_on(normalised, domain) for domain in IDENTITY_DOMAINS
    )


def form_host_verdict(scheme: str, host: str, port: int | None) -> FormHostVerdict:
    """Whether the form driver may open ``scheme://host:port``.

    The job-board denylist is asked first; then only ``https``, on the default port, to a form
    host of the five families is admitted. Everything else is refused.

    Args:
        scheme: The URL's scheme.
        host: The URL's IDNA-normalised host.
        port: The URL's explicit port, or ``None``.

    Returns:
        ``job_board`` with the board's domain, ``admitted``, or ``refused``.
    """
    normalised = _normalised(host)
    board = job_board_of(normalised) if normalised else None
    if board is not None:
        return FormHostVerdict(FormHostVerdictKind.JOB_BOARD, job_board=board)
    if (
        scheme.casefold() == HTTPS
        and port in {None, HTTPS_PORT}
        and form_family_of(normalised) in FORM_FAMILIES
    ):
        return FormHostVerdict(FormHostVerdictKind.ADMITTED)
    return FormHostVerdict(FormHostVerdictKind.REFUSED)
