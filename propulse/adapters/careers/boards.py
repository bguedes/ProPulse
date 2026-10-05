"""Public ATS boards: Greenhouse, Lever and Ashby job lists (ADR-0010, story 8.3a).

:func:`read_board` reads an employer's board through the run, from the documented public API
of its kind, and turns each job into a :class:`PostingRef`:

- Greenhouse, ``GET https://boards-api.greenhouse.io/v1/boards/{board}/jobs``:
  ``jobs[].{title, location.name, absolute_url}``;
- Lever, ``GET https://api.lever.co/v0/postings/{board}?mode=json``:
  ``[].{text, categories.location, hostedUrl}``;
- Ashby, ``GET https://api.ashbyhq.com/posting-api/job-board/{board}``:
  ``jobs[].{title, location, jobUrl}``.

A body that is not JSON is ``unparseable`` (``invalid_json``); JSON that is not the documented
list, or whose every job lacks a title or an ``https://`` URL, is ``unparseable``
(``wrong_shape``). A job without one is skipped when others have them. An empty list is
``empty`` (``source_empty``). Nothing here matches an offer or stores anything.
"""

import json
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final
from urllib.parse import quote

from propulse.domain.careers import (
    INVALID_JSON,
    NOT_REGISTERED,
    SOURCE_EMPTY,
    WRONG_SHAPE,
    IndexResult,
    IndexStatus,
    PostingRef,
    unique_postings,
)
from propulse.domain.employers import (
    ASHBY_API_HOST,
    GREENHOUSE_API_HOST,
    LEVER_API_HOST,
    AtsKind,
    Employer,
)
from propulse.ports.careers import CareersRun

HTTPS_PREFIX: Final = "https://"
JSON_ERRORS: Final = (ValueError, RecursionError)
"""Not JSON, not UTF-8, or nested past the parser's depth."""

type JobReader = Callable[[Mapping[str, object]], PostingRef | None]
"""One job of the answer as a posting, or ``None`` when it lacks a title or a URL."""
type ListReader = Callable[[object], list[object] | None]
"""The jobs in the answer, or ``None`` when it is not the documented shape."""
type Board = tuple[Callable[[str], str], ListReader, JobReader]


def _text(value: object) -> str | None:
    """``value`` as one line of text, or ``None`` when it is not a non-blank string."""
    if not isinstance(value, str):
        return None
    words = " ".join(value.split())
    return words or None


def _field(entry: Mapping[str, object], *path: str) -> object:
    """The value at ``path`` inside nested objects; ``None`` when any step is missing."""
    value: object = entry
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _ref(title: object, location: object, url: object) -> PostingRef | None:
    name = _text(title)
    link = _text(url)
    if name is None or link is None or not link.startswith(HTTPS_PREFIX) or " " in link:
        return None
    if not link.isprintable():
        return None
    return PostingRef(name, _text(location), link)


def _greenhouse_job(entry: Mapping[str, object]) -> PostingRef | None:
    return _ref(entry.get("title"), _field(entry, "location", "name"), entry.get("absolute_url"))


def _lever_job(entry: Mapping[str, object]) -> PostingRef | None:
    location = _field(entry, "categories", "location")
    return _ref(entry.get("text"), location, entry.get("hostedUrl"))


def _ashby_job(entry: Mapping[str, object]) -> PostingRef | None:
    return _ref(entry.get("title"), entry.get("location"), entry.get("jobUrl"))


def _jobs_key(document: object) -> list[object] | None:
    jobs = _field(document, "jobs") if isinstance(document, Mapping) else None
    return jobs if isinstance(jobs, list) else None


def _top_list(document: object) -> list[object] | None:
    return document if isinstance(document, list) else None


def greenhouse_url(board: str) -> str:
    """Greenhouse's public job list of ``board``."""
    return f"https://{GREENHOUSE_API_HOST}/v1/boards/{quote(board, safe='')}/jobs"


def lever_url(board: str) -> str:
    """Lever's public posting list of ``board``."""
    return f"https://{LEVER_API_HOST}/v0/postings/{quote(board, safe='')}?mode=json"


def ashby_url(board: str) -> str:
    """Ashby's public job board of ``board``."""
    return f"https://{ASHBY_API_HOST}/posting-api/job-board/{quote(board, safe='')}"


BOARDS: Final[Mapping[AtsKind, Board]] = MappingProxyType(
    {
        AtsKind.GREENHOUSE: (greenhouse_url, _jobs_key, _greenhouse_job),
        AtsKind.LEVER: (lever_url, _top_list, _lever_job),
        AtsKind.ASHBY: (ashby_url, _jobs_key, _ashby_job),
    }
)
"""Each board kind's list URL, where its jobs are in the answer, and how a job reads."""


def read_board(run: CareersRun, employer: Employer) -> IndexResult:
    """The postings ``employer``'s public ATS board lists.

    Args:
        run: The careers run the one read goes through.
        employer: A ``greenhouse``, ``lever`` or ``ashby`` registry entry with its board slug.

    Returns:
        ``ok`` with the postings; ``empty`` for an empty board; ``unreachable`` with the fetch
        status when the read is not ``ok``; ``unparseable`` when the answer is not the
        documented shape. An entry of another kind, or without a board, is ``unreachable``
        (``not_registered``) and nothing is sent.
    """
    reader = BOARDS.get(employer.kind)
    if reader is None or not employer.board:
        return IndexResult(employer.name, (), IndexStatus.UNREACHABLE, NOT_REGISTERED)
    fetched = run.get(reader[0](employer.board))
    if not fetched.ok or fetched.body is None:
        return IndexResult(employer.name, (), IndexStatus.UNREACHABLE, fetched.status.value)
    return parse_board(employer.kind, employer.name, fetched.body)


def parse_board(kind: AtsKind, name: str, body: bytes) -> IndexResult:
    """The postings a board list answer of ``kind`` holds, as :func:`read_board` reads them.

    Args:
        kind: ``greenhouse``, ``lever`` or ``ashby``.
        name: The name the result carries.
        body: The answer's raw body.

    Returns:
        ``ok``, ``empty`` or ``unparseable``, as :func:`read_board`; ``unreachable``
        (``not_registered``) for another kind.
    """
    reader = BOARDS.get(kind)
    if reader is None:
        return IndexResult(name, (), IndexStatus.UNREACHABLE, NOT_REGISTERED)
    _, jobs_of, job_of = reader
    try:
        document: object = json.loads(body)
    except JSON_ERRORS:
        return IndexResult(name, (), IndexStatus.UNPARSEABLE, INVALID_JSON)
    jobs = jobs_of(document)
    if jobs is None:
        return IndexResult(name, (), IndexStatus.UNPARSEABLE, WRONG_SHAPE)
    if not jobs:
        return IndexResult(name, (), IndexStatus.EMPTY, SOURCE_EMPTY)
    refs = unique_postings(
        ref for job in jobs if isinstance(job, Mapping) and (ref := job_of(job)) is not None
    )
    if not refs:
        return IndexResult(name, (), IndexStatus.UNPARSEABLE, WRONG_SHAPE)
    return IndexResult(name, refs, IndexStatus.OK)
