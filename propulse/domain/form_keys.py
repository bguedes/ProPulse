"""Which application form an apply URL leads to, as a key, and whether the driver may read it.

Story 6.4 stores an observed field list against ``(ATS type, employer, form)``: the form is the
apply URL normalised per family, so a second Offer whose apply URL leads to the same form (a
different query, a trailing ``/apply``) finds the list without a browser, and another posting of
the same employer never does (decision 1). :func:`form_key` admits only the URLs the driver may
open (:func:`propulse.domain.form_hosts.form_host_verdict`), so a job board, a look-alike or any
other host has no key. Per family:

- Greenhouse: the board slug (the first path segment, or ``for`` on ``/embed/job_app``) and
  ``jobs/<id>`` (or ``token``);
- Lever: the slug and the posting id, a trailing ``/apply`` dropped;
- Ashby: the organisation and the posting id, a trailing ``/application`` dropped;
- SmartRecruiters: the company identifier and the publication id;
- Workday: the tenant (the host's first label, or ``/recruiting/<tenant>`` on
  ``myworkdaysite.com``) and the career site plus the job path, a trailing ``/apply…`` dropped.

The scheme and host are lower-cased; the query, the fragment and a trailing slash are dropped
(except the embed parameters). :func:`form_readability` is the server's one answer to "may
ProPulse read this Offer's form": readable, or a closed reason (AD-17). The URL is parsed as a
string, never fetched; the domain imports no URL library.
"""

import re
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.ats import AtsType
from propulse.domain.form_hosts import form_family_of, form_host_verdict
from propulse.domain.hashing import short_hash
from propulse.domain.job_boards import job_board_of

KEY_SEPARATOR: Final = "|"
_URL: Final = re.compile(
    r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<authority>[^/?#\\]*)"
    r"(?P<path>[^?#\\]*)(?:\?(?P<query>[^#]*))?(?:#.*)?$"
)
_PORT: Final = re.compile(r"^(?P<host>[^:\[\]]+)(?::(?P<port>[0-9]{1,5}))?$")
_TOKEN: Final = re.compile(r"^[A-Za-z0-9_.~%-]+$")
"""A path segment or query value kept in a key: unreserved characters only."""
_DIGITS: Final = re.compile(r"^[0-9]+")
_LOCALE: Final = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2})?$")
GREENHOUSE_EMBED: Final = ("embed", "job_app")
GREENHOUSE_JOBS: Final = "jobs"
LEVER_APPLY: Final = "apply"
ASHBY_APPLICATION: Final = "application"
WORKDAY_APPLY: Final = "apply"
WORKDAY_RECRUITING: Final = "recruiting"
WORKDAYSITE_SUFFIX: Final = ".myworkdaysite.com"


@dataclass(frozen=True)
class FormKey:
    """The form an apply URL leads to: its ATS, its employer and the form within it."""

    ats: AtsType
    employer: str
    form: str

    @property
    def text(self) -> str:
        """``ats|employer|form``: what the store and the audit hash name."""
        return KEY_SEPARATOR.join((self.ats.value, self.employer, self.form))

    @property
    def hash(self) -> str:
        """The key's short hash: the audit names a form by it, never by its URL."""
        return short_hash(self.text)


@dataclass(frozen=True)
class _Parsed:
    scheme: str
    host: str
    port: int | None
    segments: tuple[str, ...]
    query: dict[str, str]


def _query(raw: str | None) -> dict[str, str]:
    pairs = (part.partition("=") for part in (raw or "").split("&") if part)
    return {name: value for name, _, value in pairs if name}


def _parsed(url: str) -> _Parsed | None:
    """``url`` split into its parts, the scheme and host lower-cased; ``None`` when unusable."""
    match = _URL.match(url.strip())
    if match is None or "@" in match["authority"]:
        return None
    authority = _PORT.match(match["authority"])
    if authority is None:
        return None
    port = None if authority["port"] is None else int(authority["port"])
    segments = tuple(part for part in match["path"].split("/") if part)
    return _Parsed(
        scheme=match["scheme"].casefold(),
        host=authority["host"].rstrip(".").casefold(),
        port=port,
        segments=segments,
        query=_query(match["query"]),
    )


def _tokens(*values: str | None) -> bool:
    return all(value is not None and _TOKEN.match(value) for value in values)


def _greenhouse(parsed: _Parsed) -> tuple[str, str] | None:
    if parsed.segments[:2] == GREENHOUSE_EMBED:
        board, token = parsed.query.get("for"), parsed.query.get("token")
        if board is None or token is None or not _tokens(board, token):
            return None
        return board.casefold(), f"{GREENHOUSE_JOBS}/{token}"
    if len(parsed.segments) < 3 or parsed.segments[1] != GREENHOUSE_JOBS:
        return None
    board, job = parsed.segments[0], parsed.segments[2]
    return (board.casefold(), f"{GREENHOUSE_JOBS}/{job}") if _tokens(board, job) else None


def _without_tail(segments: tuple[str, ...], tail: str) -> tuple[str, ...]:
    return segments[:-1] if segments and segments[-1].casefold() == tail else segments


def _slug_and_id(segments: tuple[str, ...]) -> tuple[str, str] | None:
    if len(segments) != 2 or not _tokens(*segments):
        return None
    return segments[0].casefold(), segments[1]


def _lever(parsed: _Parsed) -> tuple[str, str] | None:
    return _slug_and_id(_without_tail(parsed.segments, LEVER_APPLY))


def _ashby(parsed: _Parsed) -> tuple[str, str] | None:
    return _slug_and_id(_without_tail(parsed.segments, ASHBY_APPLICATION))


def _smartrecruiters(parsed: _Parsed) -> tuple[str, str] | None:
    if len(parsed.segments) < 2 or not _tokens(*parsed.segments[:2]):
        return None
    company, publication = parsed.segments[0], parsed.segments[1]
    digits = _DIGITS.match(publication)
    return company.casefold(), digits.group(0) if digits else publication


def _workday_path(segments: tuple[str, ...]) -> str | None:
    """The career site and job path: a leading locale and a trailing ``/apply…`` dropped."""
    if segments and _LOCALE.match(segments[0]):
        segments = segments[1:]
    for index, segment in enumerate(segments):
        if segment.casefold().startswith(WORKDAY_APPLY):
            segments = segments[:index]
            break
    if len(segments) < 2 or not _tokens(*segments):
        return None
    return "/".join(segments)


def _workday(parsed: _Parsed) -> tuple[str, str] | None:
    segments = parsed.segments
    if parsed.host.endswith(WORKDAYSITE_SUFFIX):
        if segments and _LOCALE.match(segments[0]):
            segments = segments[1:]
        if len(segments) < 2 or segments[0].casefold() != WORKDAY_RECRUITING:
            return None
        tenant, rest = segments[1], segments[2:]
    else:
        tenant, rest = parsed.host.split(".", 1)[0], segments
    path = _workday_path(rest)
    return None if path is None or not _tokens(tenant) else (tenant.casefold(), path)


_FAMILIES: Final = {
    AtsType.GREENHOUSE: _greenhouse,
    AtsType.LEVER: _lever,
    AtsType.ASHBY: _ashby,
    AtsType.SMARTRECRUITERS: _smartrecruiters,
    AtsType.WORKDAY: _workday,
}


def form_key(apply_url: str | None) -> FormKey | None:
    """The form ``apply_url`` leads to; ``None`` for any URL the driver may not open.

    Args:
        apply_url: The Offer's apply URL, read as a string and never fetched.

    Returns:
        The key, or ``None`` for a missing or unparsable URL, a job board, a host off the
        allowlist, or a path that names no form of its family.
    """
    parsed = _parsed(apply_url) if apply_url else None
    if parsed is None or not form_host_verdict(parsed.scheme, parsed.host, parsed.port).admitted:
        return None
    family = form_family_of(parsed.host)
    read = None if family is None else _FAMILIES.get(family)
    found = None if read is None else read(parsed)
    if family is None or found is None:
        return None
    return FormKey(ats=family, employer=found[0], form=found[1])


@unique
class UnreadableReason(StrEnum):
    """Why an Offer's form cannot be read: a closed set the frontend maps to its copy."""

    NO_APPLY_URL = "no_apply_url"
    JOB_BOARD = "job_board"
    NOT_ALLOWLISTED = "not_allowlisted"


class FormReadability(BaseModel):
    """Whether the driver may read the Offer's form, and why not.

    Attributes:
        readable: The apply URL leads to an allowlisted form with a key.
        reason: Why not; ``None`` when readable.
        board: The job board's domain, with ``job_board`` only (``linkedin.com``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    readable: bool
    reason: UnreadableReason | None = None
    board: str | None = None


READABLE: Final = FormReadability(readable=True)


def _board_host(url: str) -> str | None:
    """The host of ``url`` for the job-board check, even behind a user part (``a@linkedin.com``)."""
    match = _URL.match(url.strip())
    if match is None:
        return None
    authority = _PORT.match(match["authority"].rsplit("@", 1)[-1])
    return None if authority is None else authority["host"].rstrip(".").casefold()


def form_readability(apply_url: str | None) -> FormReadability:
    """Whether the form behind ``apply_url`` may be read, or the closed reason it may not."""
    if apply_url is None or not apply_url.strip():
        return FormReadability(readable=False, reason=UnreadableReason.NO_APPLY_URL)
    host = _board_host(apply_url)
    board = job_board_of(host) if host else None
    if board is not None:
        return FormReadability(readable=False, reason=UnreadableReason.JOB_BOARD, board=board)
    if form_key(apply_url) is None:
        return FormReadability(readable=False, reason=UnreadableReason.NOT_ALLOWLISTED)
    return READABLE
