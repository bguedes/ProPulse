"""One public board probed by slug, to propose a registry entry (story 8.6a, ADR-0010 amended).

:func:`probe_board` sends exactly one GET, through the careers run (``robots.txt``, spacing, the
per-host cap and the run's audit apply), to the documented list endpoint of a Greenhouse, Lever
or Ashby board, built by :mod:`.boards` (``greenhouse_url``, ``lever_url``, ``ashby_url``). Its
answer becomes a :class:`~propulse.domain.registry_proposals.BoardRead`:

- the documented list, even empty: ``found`` with its postings;
- a 404, or a 200 that is JSON but not the documented list (Lever's "document not found"):
  ``not_found``;
- a list whose jobs are there but none reads as a posting: ``unreachable``
  (``no_parsed_postings``), retried soon rather than taken for an absent board;
- a 200 without a body (``empty_body``), or a body that is not JSON (``invalid_json``):
  ``unreachable``;
- a 429 or a 5xx: ``unreachable``, nothing more is probed on that host this run, and the host is
  left alone across runs for its ``Retry-After`` (``backoff``);
- a network error or a timeout, the host's ``robots.txt`` unavailable or disallowing the list,
  or the run's cap reached: ``unreachable``, and nothing more is probed on that host this run;
- anything else (a refused redirect, a refused host): ``unreachable``.

:func:`board_name` reads the board's own name where the documented API gives one: Greenhouse's
``GET https://boards-api.greenhouse.io/v1/boards/{board}`` (``name``). Lever's and Ashby's
public APIs give none, and nothing is sent for them. No other path and no other host is ever
asked. Nothing here matches an offer or stores anything.
"""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final
from urllib.parse import quote

from propulse.adapters.careers.boards import BOARDS, JSON_ERRORS
from propulse.domain.careers import (
    INVALID_JSON,
    NO_PARSED_POSTINGS,
    WRONG_SHAPE,
    FetchStatus,
    unique_postings,
)
from propulse.domain.employers import GREENHOUSE_API_HOST, AtsKind
from propulse.domain.registry_proposals import BoardRead, BoardStatus
from propulse.ports.careers import CareersRun

NOT_FOUND_CODE: Final = 404
TOO_MANY_REQUESTS: Final = 429
SERVER_ERRORS: Final = range(500, 600)
STOPPING_STATUSES: Final = frozenset(
    {
        FetchStatus.ROBOTS_UNAVAILABLE,
        FetchStatus.ROBOTS_DISALLOWED,
        FetchStatus.CAP_REACHED,
        FetchStatus.NETWORK_ERROR,
    }
)
"""Fetch statuses after which the host is left alone for the rest of the run; a timeout is a
``network_error``."""
NOT_A_BOARD_KIND: Final = "not_a_board_kind"
EMPTY_BODY: Final = "empty_body"
MAX_NAME_LENGTH: Final = 200

type WallClock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def board_list_url(kind: AtsKind, slug: str) -> str | None:
    """The documented list endpoint of the ``kind`` board ``slug``; ``None`` for another kind."""
    reader = BOARDS.get(kind)
    return None if reader is None else reader[0](slug)


def greenhouse_board_url(slug: str) -> str:
    """Greenhouse's documented board endpoint of ``slug``, whose ``name`` is the employer's."""
    return f"https://{GREENHOUSE_API_HOST}/v1/boards/{quote(slug, safe='')}"


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """The seconds a ``Retry-After`` header asks for: a number, or an HTTP date; else ``None``."""
    if value is None:
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - now).total_seconds())


def _parsed(kind: AtsKind, body: bytes) -> BoardRead:
    _, jobs_of, job_of = BOARDS[kind]
    try:
        document: object = json.loads(body)
    except JSON_ERRORS:
        return BoardRead(BoardStatus.UNREACHABLE, cause=INVALID_JSON)
    jobs = jobs_of(document)
    if jobs is None:
        return BoardRead(BoardStatus.NOT_FOUND, cause=WRONG_SHAPE)
    refs = unique_postings(
        ref for job in jobs if isinstance(job, Mapping) and (ref := job_of(job)) is not None
    )
    if jobs and not refs:
        return BoardRead(BoardStatus.UNREACHABLE, cause=NO_PARSED_POSTINGS)
    return BoardRead(BoardStatus.FOUND, refs)


def probe_board(
    run: CareersRun, kind: AtsKind, slug: str, *, now: WallClock = _utc_now
) -> BoardRead:
    """Probe the ``kind`` board ``slug`` with one GET of its documented list endpoint.

    Args:
        run: The careers run the GET goes through.
        kind: ``greenhouse``, ``lever`` or ``ashby``; another kind sends nothing.
        slug: The board slug, derived from a digest company's name.
        now: The timezone-aware wall clock, for a ``Retry-After`` given as a date.

    Returns:
        What the board said (see the module).
    """
    url = board_list_url(kind, slug)
    if url is None:
        return BoardRead(BoardStatus.UNREACHABLE, cause=NOT_A_BOARD_KIND)
    fetched = run.get(url)
    if fetched.ok:
        if not fetched.body:
            return BoardRead(BoardStatus.UNREACHABLE, cause=EMPTY_BODY)
        return _parsed(kind, fetched.body)
    code = fetched.http_status
    if fetched.status is FetchStatus.HTTP_ERROR and code == NOT_FOUND_CODE:
        return BoardRead(BoardStatus.NOT_FOUND, cause=f"http_{code}")
    if fetched.status is FetchStatus.HTTP_ERROR and code is not None:
        busy = code == TOO_MANY_REQUESTS or code in SERVER_ERRORS
        return BoardRead(
            BoardStatus.UNREACHABLE,
            cause=f"http_{code}",
            stop_host=busy,
            backoff=busy,
            retry_after_s=retry_after_seconds(fetched.retry_after, now()) if busy else None,
            http_status=code if busy else None,
        )
    stop = fetched.status in STOPPING_STATUSES
    return BoardRead(BoardStatus.UNREACHABLE, cause=fetched.status.value, stop_host=stop)


def board_name(run: CareersRun, kind: AtsKind, slug: str) -> str | None:
    """The board's own name, where the documented API gives one; else ``None``.

    Greenhouse only: one GET of ``/v1/boards/{board}`` through the run, its ``name``. Lever and
    Ashby give none, and nothing is sent. A read that fails, or an answer without a usable
    name, is ``None`` too.
    """
    if kind is not AtsKind.GREENHOUSE:
        return None
    fetched = run.get(greenhouse_board_url(slug))
    if not fetched.ok or not fetched.body:
        return None
    try:
        document: object = json.loads(fetched.body)
    except JSON_ERRORS:
        return None
    name = document.get("name") if isinstance(document, Mapping) else None
    if not isinstance(name, str):
        return None
    words = " ".join(name.split())
    return words[:MAX_NAME_LENGTH] or None
