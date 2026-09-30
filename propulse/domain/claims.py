"""The claim set derived from a CV: the facts every generated document is gated against.

One claim per experience bullet, per technology and per certification title, then per summary
sentence, per position (``role — employer (period)``), per education entry (``title —
issuer``) and per language (``name (level)``), derived deterministically from a
:class:`CvDocument` by :func:`claim_items`. A claim's ``fingerprint`` is the short hash of its
normalised text, so the same fact keeps the same fingerprint across CV versions, and the
``required`` flags Bruno sets (human intent, AD-23) carry over by fingerprint.

Positions, education entries and languages are required unless Bruno says otherwise; every
other kind is required only when he marks it (:data:`DEFAULT_REQUIRED_KINDS`).
"""

from collections.abc import Iterator, Mapping
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise
from propulse.domain.hashing import short_hash

PART_SEPARATOR: Final = " — "


@unique
class ClaimKind(StrEnum):
    """Where a claim comes from."""

    BULLET = "bullet"
    TECHNOLOGY = "technology"
    CERTIFICATION = "certification"
    SUMMARY = "summary"
    POSITION = "position"
    EDUCATION = "education"
    LANGUAGE = "language"


DEFAULT_REQUIRED_KINDS: Final[frozenset[ClaimKind]] = frozenset(
    {ClaimKind.POSITION, ClaimKind.EDUCATION, ClaimKind.LANGUAGE}
)
"""The kinds a generated document may never drop unless Bruno unmarks a claim."""


class Claim(BaseModel):
    """One fact of the CV.

    Attributes:
        fingerprint: The short hash of the normalised text.
        kind: Where it comes from.
        text: The text, as in the CV.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    kind: ClaimKind
    text: str


class ClaimSet(BaseModel):
    """The claims of one CV version, unique by fingerprint, in document order.

    Attributes:
        claims: The claims.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: tuple[Claim, ...] = ()

    def fingerprints(self) -> frozenset[str]:
        """Every fingerprint in the set."""
        return frozenset(claim.fingerprint for claim in self.claims)


class ClaimStatus(BaseModel):
    """A claim with its ``required`` flag, as the claims listing shows it.

    Attributes:
        fingerprint: The claim's fingerprint.
        kind: Where it comes from; ``None`` for a cleared flag that matches no current claim.
        text: The text, as in the CV; empty for such a flag.
        required: Whether a generated document may never drop it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    kind: ClaimKind | None
    text: str
    required: bool


def fingerprint(text: str) -> str:
    """The fingerprint of a claim text: the short hash of its normalised form."""
    return short_hash(normalise(text))


def _joined(head: str, *tail: str, suffix: str = "") -> str:
    """``head — tail… (suffix)``, each empty part left out; empty when no head part is left."""
    text = PART_SEPARATOR.join(part for part in (head, *tail) if part.strip())
    if text and suffix.strip():
        return f"{text} ({suffix})"
    return text


def _items(doc: CvDocument) -> Iterator[tuple[ClaimKind, str]]:
    for item in doc.experience:
        yield from ((ClaimKind.BULLET, bullet) for bullet in item.bullets)
        yield from ((ClaimKind.TECHNOLOGY, tech) for tech in item.technologies)
    yield from ((ClaimKind.CERTIFICATION, cert.title) for cert in doc.certifications)
    yield from ((ClaimKind.SUMMARY, sentence) for sentence in doc.summary)
    for item in doc.experience:
        yield ClaimKind.POSITION, _joined(item.role, item.employer, suffix=item.period_text)
    for degree in doc.education:
        yield ClaimKind.EDUCATION, _joined(degree.title, degree.issuer)
    for language in doc.languages:
        yield ClaimKind.LANGUAGE, _joined(language.name, suffix=language.level)


def position_employers(doc: CvDocument) -> dict[str, str]:
    """Each position claim's employer, normalised, by the claim's fingerprint.

    A position whose employer is empty is left out; so is one with no claim text. When two
    positions share a fingerprint, the first one's employer is kept, like the claim itself.
    """
    employers: dict[str, str] = {}
    for item in doc.experience:
        text = _joined(item.role, item.employer, suffix=item.period_text)
        employer = normalise(item.employer)
        if normalise(text) and employer:
            employers.setdefault(fingerprint(text), employer)
    return employers


def claim_items(doc: CvDocument) -> tuple[tuple[ClaimKind, str], ...]:
    """Every claim-bearing item of ``doc``, with its kind, in claim order; the header is not one.

    Bullets and technologies in experience order, then certification titles, then summary
    sentences, positions, education entries and languages. Empty texts are left out;
    repeated texts are kept.

    Args:
        doc: The CV, canonical or generated.

    Returns:
        ``(kind, text)`` pairs.
    """
    return tuple((kind, text) for kind, text in _items(doc) if normalise(text))


def _entries(doc: CvDocument) -> Iterator[tuple[str, str]]:
    """Each claim text of ``doc`` with the whole CV entry it was derived from, in claim order."""
    for item in doc.experience:
        yield from ((bullet, bullet) for bullet in item.bullets)
        yield from ((tech, tech) for tech in item.technologies)
    for cert in doc.certifications:
        yield cert.title, " ".join((cert.title, cert.issuer, cert.period_text))
    yield from ((sentence, sentence) for sentence in doc.summary)
    for item in doc.experience:
        text = _joined(item.role, item.employer, suffix=item.period_text)
        yield text, " ".join((item.role, item.employer, item.period_text))
    for degree in doc.education:
        text = _joined(degree.title, degree.issuer)
        yield text, " ".join((degree.title, degree.issuer, degree.period_text))
    for language in doc.languages:
        yield _joined(language.name, suffix=language.level), f"{language.name} {language.level}"


def claim_entries(doc: CvDocument) -> dict[str, str]:
    """The whole CV entry each claim of ``doc`` was derived from, by the claim's fingerprint.

    A claim text drops parts of its entry (a certification keeps its title only, an education
    entry its title and issuer); the entry keeps them, its dates included. The first entry of a
    repeated fingerprint wins, like the claim itself.
    """
    entries: dict[str, str] = {}
    for text, entry in _entries(doc):
        if normalise(text):
            entries.setdefault(fingerprint(text), entry)
    return entries


def derive_claims(doc: CvDocument) -> ClaimSet:
    """Derive the claim set of ``doc`` from :func:`claim_items`.

    A text whose fingerprint was already seen is skipped, so each fact appears once, with the
    kind of its first occurrence.

    Args:
        doc: The CV.

    Returns:
        The claim set.
    """
    seen: set[str] = set()
    claims: list[Claim] = []
    for kind, text in claim_items(doc):
        key = fingerprint(text)
        if key in seen:
            continue
        seen.add(key)
        claims.append(Claim(fingerprint=key, kind=kind, text=text))
    return ClaimSet(claims=tuple(claims))


def is_required(claim: Claim, flags: Mapping[str, bool]) -> bool:
    """Bruno's flag on ``claim``, else whether its kind is required by default."""
    return flags.get(claim.fingerprint, claim.kind in DEFAULT_REQUIRED_KINDS)


def required_fingerprints(claims: ClaimSet, flags: Mapping[str, bool]) -> frozenset[str]:
    """The fingerprints of the claims of ``claims`` a generated document may never drop."""
    return frozenset(claim.fingerprint for claim in claims.claims if is_required(claim, flags))


def with_requirements(claims: ClaimSet, required: Mapping[str, bool]) -> list[ClaimStatus]:
    """Attach each claim's ``required`` flag: Bruno's, else its kind's default.

    Args:
        claims: The claim set.
        required: The flags Bruno set, by fingerprint.

    Returns:
        One status per claim, in the set's order.
    """
    return [
        ClaimStatus(
            fingerprint=claim.fingerprint,
            kind=claim.kind,
            text=claim.text,
            required=is_required(claim, required),
        )
        for claim in claims.claims
    ]
