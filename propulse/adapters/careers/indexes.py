"""An employer's posting index, whatever its ATS (ADR-0010, story 8.3a).

:func:`index_employer` reads every source a registry entry declares, through the run, and
merges them into one :class:`IndexResult`: each sitemap of a ``phenom``, ``successfactors`` or
``generic`` entry, the sitemap of each career site of a ``workday`` entry, or the public board
of a ``greenhouse``, ``lever`` or ``ashby`` entry. :func:`search_workday` asks each declared
site of a ``workday`` entry through the ``/wday/cxs`` search (undocumented and fragile), for
when the sitemap's 100-posting cap hides the posting.

A reader never raises for what a site answers: every outcome is a named status (``ok``,
``empty``, ``unreachable``, ``unparseable``) with a cause, so story 8.5 can tell a quiet
morning from a broken reader. Nothing here matches an offer, stores anything or is called by
the watcher yet (story 8.3b).
"""

from propulse.adapters.careers.boards import read_board
from propulse.adapters.careers.sitemaps import RULES, read_sitemap, workday_sitemap_url
from propulse.adapters.careers.workday_search import search
from propulse.domain.careers import (
    NOT_REGISTERED,
    IndexResult,
    IndexStatus,
    merge_index_results,
)
from propulse.domain.employers import BOARD_KINDS, SITEMAP_KINDS, AtsKind, Employer
from propulse.ports.careers import CareersRun


def _sources(run: CareersRun, employer: Employer) -> tuple[IndexResult, ...]:
    """One result per source the entry declares, read in order."""
    if employer.kind in SITEMAP_KINDS:
        rule = RULES[employer.kind]
        return tuple(read_sitemap(run, employer.name, url, rule) for url in employer.sitemaps)
    if employer.kind is AtsKind.WORKDAY and employer.host:
        rule = RULES[AtsKind.WORKDAY]
        return tuple(
            read_sitemap(run, employer.name, workday_sitemap_url(employer.host, site), rule)
            for site in employer.sites
        )
    if employer.kind in BOARD_KINDS:
        return (read_board(run, employer),)
    return ()


def index_employer(run: CareersRun, employer: Employer) -> IndexResult:
    """Every posting ``employer`` publishes, from the sources its registry entry declares.

    Args:
        run: The careers run every read goes through.
        employer: A registry entry.

    Returns:
        The merged result: all the postings found, one per URL, with the worst source's status
        and cause (see ``merge_index_results``); ``unreachable`` (``not_registered``) when the
        entry declares no source, and nothing is sent.
    """
    results = _sources(run, employer)
    if not results:
        return IndexResult(employer.name, (), IndexStatus.UNREACHABLE, NOT_REGISTERED)
    return merge_index_results(employer.name, results)


def search_workday(run: CareersRun, employer: Employer, text: str) -> IndexResult:
    """The postings each declared site of a Workday ``employer`` returns for ``text``.

    Undocumented and fragile: see :mod:`.workday_search`.

    Args:
        run: The careers run every page goes through.
        employer: A ``workday`` registry entry.
        text: The search text, typically the offer's title.

    Returns:
        The sites' merged result; ``unreachable`` (``not_registered``) for an entry that is not
        Workday or declares no site, and nothing is sent.
    """
    if employer.kind is not AtsKind.WORKDAY or not employer.sites:
        return IndexResult(employer.name, (), IndexStatus.UNREACHABLE, NOT_REGISTERED)
    results = tuple(search(run, employer, site, text) for site in employer.sites)
    return merge_index_results(employer.name, results)
