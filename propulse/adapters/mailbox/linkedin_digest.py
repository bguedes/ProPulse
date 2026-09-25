"""The LinkedIn job-alert digest parser (story 2.3, ADR-0003): stdlib ``email`` only.

It reads the ``text/plain`` part of an e-mail from an allowed sender, and only when Gmail
vouches for it: the topmost ``Authentication-Results`` header must come from ``mx.google.com``
and show ``dmarc=pass`` for ``header.from=linkedin.com``; any other message is
``unauthenticated`` and left aside, since its cards would feed the Scorer. A message whose text
holds no ``/jobs/view/<digits>`` link at all (a notice from the same sender) is ``not_digest``
and left aside too. A job card is anchored on
a line ``Voir l’offre d’emploi : <url>`` (or ``View job: <url>``), the URL holding
``/jobs/view/<digits>``; the apostrophe may be ``’`` or ``'`` and the colon may follow a
no-break space. A card's fields are the **significant lines** of its region (since the previous
separator ``-----…`` or the previous anchor), and a readable card has **exactly three**: the
title, the company and the location. Any other count makes the card unparseable, so an unknown
extra line never shifts the fields silently; a card without a location is unparseable too.

These rules remove lines before the count:

- blank lines;
- noise lines (:data:`NOISE`, whole line, any case): people counts (``N relations``,
  ``N connections``, ``N ancien(s) collègue(s)``, ``N former colleague(s)``, ``N (school)
  alumni``/``alum``/``alumnus``, ``N ancien(ne)(s) élève(s)``); badges (``Cette entreprise recrute
  activement``, ``Actively recruiting``, ``Candidature simplifiée``, ``Easy Apply``, ``Promu``,
  ``Promoted``, ``Sponsorisé``, ``Sponsored``); buttons (``Postulez avec un CV et un profil``,
  ``Apply with resume & profile``, ``Postuler maintenant``, ``Apply now``); a relative age
  (``il y a 2 jours``, ``Publié il y a 3 heures``, ``2 days ago``, ``Posted 1 week ago``); and a
  salary line made only of amounts with a currency (``60 000 € - 80 000 €``, ``€60K – €80K``,
  ``$120K/yr``);
- opening lines, after Unicode NFC normalisation, with ``’``, ``‘`` and ``ʼ`` read as ``'``,
  casefolded: those starting with one of :data:`OPENINGS` (the digest's header such as ``Votre
  alerte Emploi pour …`` or ``Élargissez votre recherche``, a section heading ``Offres d’emploi
  <X>``, a ``Voir toutes les offres…`` line, the saved-job reminder lines) or matching one of
  :data:`OPENING_PATTERNS` (a counted header such as ``Plus de 30 nouvelles offres …`` or
  ``30 new jobs match …``; a title merely starting with ``Plus de`` is still a field);
- lines holding a link (:data:`URL`: ``http(s)://``, or ``www.`` or ``linkedin.com/`` starting a
  word and followed by more text);
- in the region before the first anchor only, the leading blank-separated block when it holds
  an opening line and another block follows: the digest's header, with any sibling line such as
  ``Gérer vos alertes``.

Each card becomes a :class:`RawOffer` with source ``linkedin``, the job id as native id and the
canonical listing URL ``https://www.linkedin.com/jobs/view/<id>/``. The tracking URL is never
kept: it carries sign-in tokens. ``posted_date`` is the digest's ``Date`` header, as a UTC date;
the digest itself carries that header as ``sent_at``, so a changed format can be traced to it.
"""

import email
import email.policy
import re
import unicodedata
from collections.abc import Collection, Iterator
from datetime import datetime
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Final

from pydantic import ValidationError

from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer, snippet
from propulse.domain.watcher import ParsedDigest, date_header_utc

LISTING_URL: Final = "https://www.linkedin.com/jobs/view/{job_id}/"
SNIPPET_SEPARATOR: Final = " · "
MAX_FIELD_LENGTH: Final = 300
MAX_JOB_ID_DIGITS: Final = 20
CARD_LINES: Final = 3
ANCHOR: Final = re.compile(
    r"(?:Voir l[’']offre d[’']emploi|View job)\s*:\s*(?P<url>https?://\S+)", re.IGNORECASE
)
JOB_ID: Final = re.compile(r"/jobs/view/(?P<id>\d+)(?:[/?#]|$)")
SEPARATOR: Final = re.compile(r"-{5,}")
ANY_JOB_LINK: Final = re.compile(r"/jobs/view/\d+")
URL: Final = re.compile(r"(?:https?://|\bwww\.|\blinkedin\.com/)\S", re.IGNORECASE)
_APOSTROPHES: Final = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})
OPENINGS: Final = (
    "votre alerte",
    "de nouvelles offres",
    "élargissez votre recherche",
    "recommandations basées",
    "offres d'emploi",
    "voir toutes les offres",
    "your job alert",
    "new jobs match",
    "jobs similar to",
    "jobs for you",
    "recommended for you",
    "recommendations based on",
    "see all jobs",
    "votre offre d'emploi enregistrée",
    "vos autres offres d'emploi enregistrées",
    "your saved job at",
    "your other saved jobs",
)
"""How a digest's opening, section heading or section footer line starts, as
:func:`_normalise` leaves it. Such a line is never a card field."""
OPENING_PATTERNS: Final = (
    re.compile(r"plus de \d[\d\s.,]*nouvelles offres"),
    re.compile(r"more than \d[\d\s.,]*new jobs"),
    re.compile(r"\d[\d\s.,]*\s+(?:nouvelles?\s+offres?|new\s+jobs?)\b"),
)
"""Opening lines that start with a count (``Plus de 30 nouvelles offres …``), matched on the
casefolded line; a bare ``Plus de`` never is."""
AUTHSERV_ID: Final = "mx.google.com"
LINKEDIN_DOMAIN: Final = "linkedin.com"
_DMARC_PASS: Final = re.compile(r"dmarc=pass\b.*\bheader\.from=(?P<domain>[^\s;]+)", re.IGNORECASE)
_CURRENCY: Final = r"[€$£]|\b(?:EUR|USD|GBP)\b"
_AMOUNT: Final = rf"(?:(?:{_CURRENCY})\s*)?\d[\d\s.,]*(?:\s*k\b)?(?:\s*(?:{_CURRENCY}))?"
NOISE: Final = (
    re.compile(r"\d[\d\s.,]*(relations?|connections?)", re.IGNORECASE),
    re.compile(r"Cette entreprise recrute activement|Actively recruiting", re.IGNORECASE),
    re.compile(r"Candidature simplifi[ée]e|Easy Apply", re.IGNORECASE),
    re.compile(
        r"Postulez avec un CV et un profil|Apply with resume (?:&|and) profile", re.IGNORECASE
    ),
    re.compile(r"Postuler maintenant|Apply now", re.IGNORECASE),
    re.compile(
        r"\d[\d\s.,]*(?:ancien(?:ne)?s?\s+(?:coll[èe]gues?|[ée]l[èe]ves?)"
        r"|former\s+colleagues?|(?:school\s+)?alum(?:ni|nus|na|nae)?)",
        re.IGNORECASE,
    ),
    re.compile(r"Promu|Promoted|Sponsoris[ée]|Sponsored", re.IGNORECASE),
    re.compile(
        r"(?:Publi[ée]\s+)?il\s+y\s+a\s+\d+\s+(?:minutes?|heures?|jours?|semaines?|mois)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:Posted\s+)?\d+\s+(?:minutes?|hours?|days?|weeks?|months?)\s+ago", re.IGNORECASE
    ),
    re.compile(
        rf"(?=.*(?:{_CURRENCY}))(?:{_AMOUNT})(?:\s*(?:-|–|—|à|to)\s*(?:{_AMOUNT}))?"
        r"\s*(?:/\s*(?:an|yr|year|h|hr|hour)|par\s+an|per\s+year|per\s+hour|par\s+heure)?",
        re.IGNORECASE,
    ),
)
"""Card lines that are never a field, matched on the whole (NFC-normalised) line."""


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


def _sent_at(message: EmailMessage) -> datetime | None:
    """The ``Date`` header in UTC (a zone-less one is read as UTC); ``None`` when unreadable."""
    try:
        header = message["Date"]
    except (TypeError, ValueError, IndexError):  # a malformed header; overflow is handled below
        return None
    return None if header is None else date_header_utc(str(header))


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


def _normalise(line: str) -> str:
    """``line`` in NFC, every apostrophe as ``'``, casefolded: how openings are compared."""
    return unicodedata.normalize("NFC", line).translate(_APOSTROPHES).casefold()


_OPENING_PREFIXES: Final = tuple(_normalise(opening) for opening in OPENINGS)


def _is_opening(line: str) -> bool:
    """Whether ``line`` opens a digest or a section, or closes a section."""
    folded = _normalise(line)
    return folded.startswith(_OPENING_PREFIXES) or any(
        pattern.match(folded) for pattern in OPENING_PATTERNS
    )


def _is_significant(line: str) -> bool:
    """Not blank, not a noise line, not an opening line, and no link."""
    composed = unicodedata.normalize("NFC", line)
    return (
        bool(line)
        and URL.search(line) is None
        and not _is_opening(line)
        and not any(pattern.fullmatch(composed) for pattern in NOISE)
    )


def _without_header_block(lines: list[str]) -> list[str]:
    """The first region without its leading block, when that block holds an opening line.

    The block ends at the first blank line; it is dropped only when another block follows.
    """
    stripped = [line.strip() for line in lines]
    start = next((i for i, line in enumerate(stripped) if line), None)
    if start is None:
        return lines
    end = next((i for i in range(start, len(stripped)) if not stripped[i]), None)
    if end is None or not any(stripped[i] for i in range(end, len(stripped))):
        return lines
    if not any(_is_opening(line) for line in stripped[start:end]):
        return lines
    return lines[end:]


def _fields(lines: list[str], *, first: bool) -> list[str]:
    """The significant lines of a card's region; a readable card has exactly three."""
    kept = _without_header_block(lines) if first else lines
    return [stripped for line in kept if _is_significant(stripped := line.strip())]


def _regions(text: str) -> Iterator[tuple[list[str], str, bool]]:
    """Yield each anchored card: its lines, its anchor's URL, and whether it is the first."""
    region: list[str] = []
    first = True
    for line in text.splitlines():
        stripped = line.strip()
        if SEPARATOR.fullmatch(stripped):
            region = []
            continue
        anchor = ANCHOR.fullmatch(stripped)
        if anchor is not None and JOB_ID.search(anchor["url"]) is not None:
            yield region, anchor["url"], first
            region, first = [], False
            continue
        region.append(line)


def _card(lines: list[str], url: str, first: bool, sent_at: datetime | None) -> RawOffer | None:
    """The card's Offer, or ``None`` when it cannot be read."""
    found = JOB_ID.search(url)
    fields = _fields(lines, first=first)
    if found is None or len(fields) != CARD_LINES:
        return None
    job_id = found["id"]
    title, company, location = fields
    if len(job_id) > MAX_JOB_ID_DIGITS or any(len(part) > MAX_FIELD_LENGTH for part in fields):
        return None
    try:
        return RawOffer(
            source=LINKEDIN_SOURCE,
            native_id=job_id,
            title=title,
            company=company,
            location=location,
            posted_date=None if sent_at is None else sent_at.date(),
            listing_url=canonical_listing_url(job_id),
            snippet=snippet(SNIPPET_SEPARATOR.join(fields)),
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
    sent_at = _sent_at(message)
    if not is_authenticated(message):
        return ParsedDigest(
            digest_hash=digest_hash, kind="unauthenticated", cards=(), sent_at=sent_at
        )
    text = _plain_text(message)
    if text is None:
        return ParsedDigest(digest_hash=digest_hash, cards=(), sent_at=sent_at)
    if ANY_JOB_LINK.search(text) is None:
        return ParsedDigest(digest_hash=digest_hash, kind="not_digest", cards=(), sent_at=sent_at)
    cards: list[RawOffer] = []
    unparsed = 0
    for lines, url, first in _regions(text):
        card = _card(lines, url, first, sent_at)
        if card is None:
            unparsed += 1
        else:
            cards.append(card)
    return ParsedDigest(
        digest_hash=digest_hash, cards=tuple(cards), unparsed=unparsed, sent_at=sent_at
    )


class LinkedInDigestParser:
    """:func:`parse_digest` bound to the configured senders; a ``DigestParser``."""

    def __init__(self, senders: Collection[str]) -> None:
        """Bind the allowed senders, lowercased."""
        self._senders = frozenset(sender.lower() for sender in senders)

    def __call__(self, raw: bytes) -> ParsedDigest | None:
        """Parse ``raw``; see :func:`parse_digest`."""
        return parse_digest(raw, self._senders)
