"""The LinkedIn job-alert digest parser (story 2.3, ADR-0003): stdlib ``email`` only.

It reads the ``text/plain`` part of an e-mail from an allowed sender, and only when Gmail
vouches for it: the topmost ``Authentication-Results`` header must come from ``mx.google.com``
and show ``dmarc=pass`` for ``header.from=linkedin.com``; any other message is
``unauthenticated`` and left aside, since its cards would feed the Scorer. A message whose text
holds no ``/jobs/view/<digits>`` link at all (a notice from the same sender) is ``not_digest``
and left aside too. A job card is anchored on
a line ``Voir l’offre d’emploi : <url>`` (or ``View job: <url>``), the URL holding
``/jobs/view/<digits>``; the apostrophe may be ``’`` or ``'`` and the colon may follow a
no-break space. A card's fields are the non-empty lines between the previous separator
(``-----…``) or the previous anchor and its anchor, noise lines dropped (``N relations``,
``N connections``, ``Cette entreprise recrute activement``, ``Actively recruiting``,
``Candidature simplifiée``, ``Easy Apply``). The first three are the title, the company and
the location; fewer than two make the card unparseable.

The digest opens with a header block before its first card (``Votre alerte Emploi pour …`` or
``Offres d’emploi similaires à … <url>``). It has no anchor label, so it is never a card: when
nothing separates it from the first card, the first block of that card's lines (up to a blank
line) is dropped when it holds a known header line (:data:`HEADER_PREFIXES`).

Each card becomes a :class:`RawOffer` with source ``linkedin``, the job id as native id and the
canonical listing URL ``https://www.linkedin.com/jobs/view/<id>/``. The tracking URL is never
kept: it carries sign-in tokens. ``posted_date`` is the digest's ``Date`` header, as a UTC date.
"""

import email
import email.policy
import re
from collections.abc import Collection, Iterator
from datetime import UTC, date
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from typing import Final

from pydantic import ValidationError

from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer, snippet
from propulse.domain.watcher import ParsedDigest

LISTING_URL: Final = "https://www.linkedin.com/jobs/view/{job_id}/"
SNIPPET_SEPARATOR: Final = " · "
MAX_FIELD_LENGTH: Final = 300
MAX_JOB_ID_DIGITS: Final = 20
MIN_CARD_LINES: Final = 2
ANCHOR: Final = re.compile(
    r"(?:Voir l[’']offre d[’']emploi|View job)\s*:\s*(?P<url>https?://\S+)", re.IGNORECASE
)
JOB_ID: Final = re.compile(r"/jobs/view/(?P<id>\d+)(?:[/?#]|$)")
SEPARATOR: Final = re.compile(r"-{5,}")
ANY_JOB_LINK: Final = re.compile(r"/jobs/view/\d+")
HEADER_PREFIXES: Final = (
    "votre alerte",
    "de nouvelles offres",
    "offres d'emploi similaires",
    "your job alert",
    "new jobs match",
    "jobs similar to",
)
"""The opening lines of a digest's header block, casefolded, with a plain apostrophe."""
AUTHSERV_ID: Final = "mx.google.com"
LINKEDIN_DOMAIN: Final = "linkedin.com"
_DMARC_PASS: Final = re.compile(r"dmarc=pass\b.*\bheader\.from=(?P<domain>[^\s;]+)", re.IGNORECASE)
NOISE: Final = (
    re.compile(r"\d[\d\s.,]*(relations?|connections?)", re.IGNORECASE),
    re.compile(r"Cette entreprise recrute activement|Actively recruiting", re.IGNORECASE),
    re.compile(r"Candidature simplifi[ée]e|Easy Apply", re.IGNORECASE),
)


def canonical_listing_url(job_id: str) -> str:
    """``https://www.linkedin.com/jobs/view/<id>/``: no query, so no token."""
    return LISTING_URL.format(job_id=job_id)


def _sender(message: EmailMessage) -> str | None:
    """The ``From`` address, lowercased; ``None`` when there is not exactly one."""
    try:
        addresses = [address for _, address in getaddresses(message.get_all("From", []))]
    except (TypeError, ValueError, IndexError):
        return None
    return addresses[0].strip().lower() if len(addresses) == 1 else None


def _posted_date(message: EmailMessage) -> date | None:
    """The ``Date`` header as a UTC date; ``None`` when it is absent or unreadable."""
    try:
        header = message["Date"]
        if header is None:
            return None
        moment = parsedate_to_datetime(str(header))
    except (TypeError, ValueError, IndexError):
        return None
    if moment.tzinfo is None:
        return moment.date()
    return moment.astimezone(UTC).date()


def _plain_text(message: EmailMessage) -> str | None:
    """The decoded ``text/plain`` part, or ``None`` when there is none or it cannot be read."""
    try:
        part = message.get_body(preferencelist=("plain",))
        if part is None:
            return None
        content = part.get_content()
    except (LookupError, ValueError, TypeError, AttributeError):
        return None
    return content if isinstance(content, str) else None


def _is_noise(line: str) -> bool:
    return any(pattern.fullmatch(line) for pattern in NOISE)


def _blocks(lines: list[str]) -> list[list[str]]:
    """Split ``lines`` on blank lines into blocks of non-noise lines; empty blocks dropped."""
    blocks: list[list[str]] = [[]]
    for line in lines:
        stripped = line.strip()
        if not stripped:
            blocks.append([])
        elif not _is_noise(stripped):
            blocks[-1].append(stripped)
    return [block for block in blocks if block]


def _is_header(block: list[str]) -> bool:
    """Whether ``block`` holds a known digest header line."""
    return any(line.replace("\u2019", "'").casefold().startswith(HEADER_PREFIXES) for line in block)


def _fields(lines: list[str], *, opening: bool) -> list[str]:
    """A card's field lines; for the opening card, without the digest's header block."""
    blocks = _blocks(lines)
    if opening and len(blocks) > 1 and _is_header(blocks[0]):
        blocks = blocks[1:]
    return [line for block in blocks for line in block]


def _regions(text: str) -> Iterator[tuple[list[str], str, bool]]:
    """Yield each anchored card: its lines, its anchor's URL, and whether it opens the digest."""
    region: list[str] = []
    bounded = False
    for line in text.splitlines():
        stripped = line.strip()
        if SEPARATOR.fullmatch(stripped):
            region, bounded = [], True
            continue
        anchor = ANCHOR.fullmatch(stripped)
        if anchor is not None and JOB_ID.search(anchor["url"]) is not None:
            yield region, anchor["url"], not bounded
            region, bounded = [], True
            continue
        region.append(line)


def _card(lines: list[str], url: str, opening: bool, posted: date | None) -> RawOffer | None:
    """The card's Offer, or ``None`` when it cannot be read."""
    found = JOB_ID.search(url)
    fields = _fields(lines, opening=opening)
    if found is None or len(fields) < MIN_CARD_LINES:
        return None
    job_id = found["id"]
    title, company, *rest = fields
    location = rest[0] if rest else None
    parts = [part for part in (title, company, location) if part is not None]
    if len(job_id) > MAX_JOB_ID_DIGITS or any(len(part) > MAX_FIELD_LENGTH for part in parts):
        return None
    try:
        return RawOffer(
            source=LINKEDIN_SOURCE,
            native_id=job_id,
            title=title,
            company=company,
            location=location,
            posted_date=posted,
            listing_url=canonical_listing_url(job_id),
            snippet=snippet(SNIPPET_SEPARATOR.join(parts)),
        )
    except ValidationError:
        return None


def is_authenticated(message: EmailMessage) -> bool:
    """Whether Gmail's own, topmost ``Authentication-Results`` vouches for LinkedIn.

    The topmost header is the one Gmail added on receipt; any header below it could have been
    written by the sender. It must name ``mx.google.com`` and show ``dmarc=pass`` with
    ``header.from=linkedin.com``.
    """
    try:
        headers = message.get_all("Authentication-Results", [])
    except (TypeError, ValueError, IndexError):
        return False
    if not headers:
        return False
    authserv, _, results = " ".join(str(headers[0]).split()).partition(";")
    if authserv.strip().casefold() != AUTHSERV_ID:
        return False
    for clause in results.split(";"):
        found = _DMARC_PASS.search(clause.strip())
        if found is not None and clause.strip().casefold().startswith("dmarc="):
            return found["domain"].casefold() == LINKEDIN_DOMAIN
    return False


def parse_digest(raw: bytes, senders: Collection[str]) -> ParsedDigest | None:
    """Read one raw e-mail into its job cards.

    Args:
        raw: The whole message, as the mailbox returned it.
        senders: The allowed sender addresses, lowercase.

    Returns:
        ``None`` when the message is not from an allowed sender. An ``unauthenticated`` or
        ``not_digest`` result, without cards, for a message to leave aside. Otherwise the
        digest: its hash, its cards in order, and how many anchored cards could not be read. A
        digest with no card, or any unreadable one, reports a changed format.
    """
    message = email.message_from_bytes(raw, _class=EmailMessage, policy=email.policy.default)
    if _sender(message) not in senders:
        return None
    digest_hash = short_hash(raw)
    if not is_authenticated(message):
        return ParsedDigest(digest_hash=digest_hash, kind="unauthenticated", cards=())
    text = _plain_text(message)
    if text is None:
        return ParsedDigest(digest_hash=digest_hash, cards=())
    if ANY_JOB_LINK.search(text) is None:
        return ParsedDigest(digest_hash=digest_hash, kind="not_digest", cards=())
    posted = _posted_date(message)
    cards: list[RawOffer] = []
    unparsed = 0
    for lines, url, opening in _regions(text):
        card = _card(lines, url, opening, posted)
        if card is None:
            unparsed += 1
        else:
            cards.append(card)
    return ParsedDigest(digest_hash=digest_hash, cards=tuple(cards), unparsed=unparsed)


class LinkedInDigestParser:
    """:func:`parse_digest` bound to the configured senders; a ``DigestParser``."""

    def __init__(self, senders: Collection[str]) -> None:
        """Bind the allowed senders, lowercased."""
        self._senders = frozenset(sender.lower() for sender in senders)

    def __call__(self, raw: bytes) -> ParsedDigest | None:
        """Parse ``raw``; see :func:`parse_digest`."""
        return parse_digest(raw, self._senders)
