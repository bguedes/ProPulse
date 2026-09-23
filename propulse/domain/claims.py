"""The claim set derived from a CV: the facts every generated document is gated against.

One claim per experience bullet, per technology and per certification title, derived
deterministically from a :class:`CvDocument`. A claim's ``fingerprint`` is the short hash of
its normalised text, so the same fact keeps the same fingerprint across CV versions, and the
``required`` flags Bruno sets (human intent, AD-23) carry over by fingerprint.
"""

from enum import StrEnum, unique

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise
from propulse.domain.hashing import short_hash


@unique
class ClaimKind(StrEnum):
    """Where a claim comes from."""

    BULLET = "bullet"
    TECHNOLOGY = "technology"
    CERTIFICATION = "certification"


class Claim(BaseModel):
    """One fact of the CV.

    Attributes:
        fingerprint: The short hash of the normalised text.
        kind: Bullet, technology or certification.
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
        kind: Bullet, technology or certification.
        text: The text, as in the CV.
        required: Whether a generated document may never drop it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    kind: ClaimKind
    text: str
    required: bool


def fingerprint(text: str) -> str:
    """The fingerprint of a claim text: the short hash of its normalised form."""
    return short_hash(normalise(text))


def derive_claims(doc: CvDocument) -> ClaimSet:
    """Derive the claim set of ``doc``.

    Bullets and technologies come in experience order, then certification titles. A text
    whose fingerprint was already seen is skipped, so each fact appears once, with the kind of
    its first occurrence. Empty texts yield no claim.

    Args:
        doc: The CV.

    Returns:
        The claim set.
    """
    candidates: list[tuple[ClaimKind, str]] = []
    for item in doc.experience:
        candidates.extend((ClaimKind.BULLET, bullet) for bullet in item.bullets)
        candidates.extend((ClaimKind.TECHNOLOGY, tech) for tech in item.technologies)
    candidates.extend((ClaimKind.CERTIFICATION, cert.title) for cert in doc.certifications)
    seen: set[str] = set()
    claims: list[Claim] = []
    for kind, text in candidates:
        if not normalise(text):
            continue
        key = fingerprint(text)
        if key in seen:
            continue
        seen.add(key)
        claims.append(Claim(fingerprint=key, kind=kind, text=text))
    return ClaimSet(claims=tuple(claims))


def with_requirements(claims: ClaimSet, required: dict[str, bool]) -> list[ClaimStatus]:
    """Attach each claim's ``required`` flag; a fingerprint with no flag is not required.

    Args:
        claims: The claim set.
        required: The flags, by fingerprint.

    Returns:
        One status per claim, in the set's order.
    """
    return [
        ClaimStatus(
            fingerprint=claim.fingerprint,
            kind=claim.kind,
            text=claim.text,
            required=required.get(claim.fingerprint, False),
        )
        for claim in claims.claims
    ]
