"""The job boards ProPulse never reads, refused by name (ADR-0003, ADR-0008, ADR-0010).

One denylist, shared by the employer registry (epic 8) and the form driver (story 6.2): a host
that is one of these domains, or a subdomain of one, is a job board. Nothing here fetches.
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
)


def job_board_of(host: str) -> str | None:
    """The job board ``host`` belongs to, or ``None`` when it is none of them.

    Args:
        host: A host name; compared case-insensitively, a trailing dot ignored.

    Returns:
        The denylisted domain ``host`` is or is a subdomain of (``linkedin.com`` for
        ``www.linkedin.com``), or ``None``.
    """
    normalised = host.rstrip(".").casefold()
    return next((domain for domain in JOB_BOARD_DOMAINS if is_on(normalised, domain)), None)
