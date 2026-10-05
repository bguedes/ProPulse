"""Careers adapter: the fetcher of declared employer careers hosts and its readers (ADR-0010).

Imported only by the composition root. It is the one place outside the form driver allowed to
reach an employer or ATS host, only by GET, but for the Workday ``/wday/cxs`` search's POST. The
readers (:mod:`.indexes`) turn sitemaps, ATS board APIs and that search into posting lists, and
:mod:`.postings` reads one candidate's posting, its text and its apply URL (story 8.4a), and
:mod:`.probe` tries one public board slug, to propose a registry entry (story 8.6a).
Never imports LangGraph, LangChain, ``keyring``, ``playwright`` or ``companion``.
"""

from propulse.adapters.careers.fetcher import (
    HttpCareersFetcher,
    HttpCareersRun,
    careers_cache_dir,
    user_agent,
)
from propulse.adapters.careers.indexes import index_employer, search_workday
from propulse.adapters.careers.postings import read_posting
from propulse.adapters.careers.probe import board_list_url, board_name, probe_board

__all__ = [
    "HttpCareersFetcher",
    "HttpCareersRun",
    "board_list_url",
    "board_name",
    "careers_cache_dir",
    "index_employer",
    "probe_board",
    "read_posting",
    "search_workday",
    "user_agent",
]
