"""Careers adapter: the GET-only fetcher of declared employer careers hosts (ADR-0010).

Imported only by the composition root. It is the one place outside the form driver allowed to
reach an employer or ATS host, and only by GET. Never imports LangGraph, LangChain, ``keyring``,
``playwright`` or ``companion``.
"""

from propulse.adapters.careers.fetcher import (
    HttpCareersFetcher,
    HttpCareersRun,
    careers_cache_dir,
    user_agent,
)

__all__ = ["HttpCareersFetcher", "HttpCareersRun", "careers_cache_dir", "user_agent"]
