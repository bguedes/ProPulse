"""The job boards ProPulse never reads, refused by name (ADR-0003, ADR-0008, ADR-0010).

One denylist, shared by the employer registry (epic 8) and the form driver (story 6.2): a host
that is one of these domains, or a subdomain of one, is a job board; so is Indeed, Glassdoor or
StepStone under any country domain. Nothing here fetches.
"""

from typing import Final

from propulse.domain.export import LINKEDIN_HOST
from propulse.domain.hosts import is_on

JOB_BOARD_DOMAINS: Final[tuple[str, ...]] = (
    LINKEDIN_HOST,
    "lnkd.in",
    "indeed.com",
    "indeed.fr",
    "indeed.de",
    "indeed.co.uk",
    "welcometothejungle.com",
    "welcometothejungle.co",
    "glassdoor.com",
    "glassdoor.fr",
    "glassdoor.co.uk",
    "monster.com",
    "monster.fr",
    "apec.fr",
    "hellowork.com",
    "jobteaser.com",
    "otta.com",
    "stepstone.fr",
    "welcomekit.co",
    "wellfound.com",
    "angel.co",
    "cadremploi.fr",
    "francetravail.fr",
    "pole-emploi.fr",
    "meteojob.com",
    "jobijoba.com",
    "talent.com",
    "jooble.org",
    "ziprecruiter.com",
    "xing.com",
)
JOB_BOARD_BRANDS: Final[tuple[str, ...]] = ("indeed", "glassdoor", "stepstone")
"""Boards refused under every country domain: ``<brand>.<tld>`` or ``<brand>.<sld>.<cctld>``
(``indeed.com.au``, ``stepstone.de``, ``glassdoor.co.uk``), whatever the subdomain."""
MAX_SUFFIX_LABEL: Final = 3
"""A country suffix's labels are at most this long (``com``, ``co``, ``uk``, ``de``)."""


def job_board_of(host: str) -> str | None:
    """The job board ``host`` belongs to, or ``None`` when it is none of them.

    Args:
        host: A host name; compared case-insensitively, a trailing dot ignored.

    Returns:
        The denylisted domain ``host`` is or is a subdomain of (``linkedin.com`` for
        ``www.linkedin.com``), or ``None``.
    """
    normalised = host.rstrip(".").casefold()
    named = next((domain for domain in JOB_BOARD_DOMAINS if is_on(normalised, domain)), None)
    return named or _brand_of(normalised)


def _brand_of(host: str) -> str | None:
    """``<brand>.<suffix>`` when ``host`` is a board brand under a country suffix, else ``None``."""
    labels = host.split(".")
    for at, label in enumerate(labels):
        rest = labels[at + 1 :]
        if (
            label in JOB_BOARD_BRANDS
            and 1 <= len(rest) <= 2  # noqa: PLR2004 - a TLD, or an SLD and a ccTLD
            and all(0 < len(part) <= MAX_SUFFIX_LABEL for part in rest)
        ):
            return ".".join((label, *rest))
    return None
