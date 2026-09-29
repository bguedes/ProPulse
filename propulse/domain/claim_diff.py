"""The claim comparator (AD-11): nothing invented, nothing required dropped.

Pure code, no model call. It reads the canonical :class:`ClaimSet`, the fingerprints Bruno
requires, the generated :class:`CvDocument`, the :class:`ClaimExtraction` the
``CLAIM_EXTRACTOR`` role returned for that document, and each canonical position's employer.

Output items are enumerated from the output document by :func:`numbered_items` (the header is
not one: ``keep_header`` already restores it); the extractor receives that numbered list and
answers each item's id with the canonical fingerprints it restates, so it never retypes an
item. An item whose normalised text equals a canonical claim's matches that claim without the
model. Any other item is a **fabrication** when no answer names its id (``not_extracted``), its
answer lists no source (``no_source``), a source is a fingerprint the canonical set lacks
(``unknown_source``), a name differs (``name_differs``: a technology that is not a canonical
technology, or a position that lacks the employer of one of its position sources), or one of
its digit runs is absent from its sources' texts (``numbers_differ``). A required fingerprint
no item covers is a **drop**; a source covers a claim only from an item of that claim's kind.
Either fails the gate.

The model only states which canonical claims an item restates; the comparator checks every
pairing it can check and treats anything unpaired as invented. No fuzzy matching, no verdict
from a model.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.claims import Claim, ClaimKind, ClaimSet, claim_items
from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise

COMPARATOR_VERSION: Final = "claim-diff-2"
"""Folded into the adaptation's config version: a new comparator makes every adaptation stale."""

type FabricationReason = Literal[
    "not_extracted", "no_source", "unknown_source", "numbers_differ", "name_differs"
]

FABRICATION_REASONS: Final[tuple[FabricationReason, ...]] = (
    "not_extracted",
    "no_source",
    "unknown_source",
    "numbers_differ",
    "name_differs",
)
_DIGITS: Final = re.compile(r"\d+")
_THOUSANDS: Final = re.compile(r"(?<=\d)[   ,.](?=\d{3}(?!\d))")
"""A space, no-break space, narrow no-break space, comma or dot grouping thousands."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NumberedItem(_Frozen):
    """One claim-bearing item of a generated CV, as the extractor receives it.

    Attributes:
        id: The item's number, from 1, in :func:`claim_items` order.
        kind: The kind of item.
        text: The item, as the generated CV writes it.
    """

    id: int
    kind: ClaimKind
    text: str


class ExtractedClaim(_Frozen):
    """The extractor's pairing of one numbered item.

    Attributes:
        id: The item's number.
        sources: The fingerprints of the canonical claims it restates; empty when none.
    """

    id: int
    sources: tuple[str, ...] = ()


class ClaimExtraction(_Frozen):
    """What the ``CLAIM_EXTRACTOR`` role answers: one pairing per numbered item.

    Attributes:
        claims: The pairings.
    """

    claims: tuple[ExtractedClaim, ...] = Field(default=())


class Finding(_Frozen):
    """One fabricated item.

    Attributes:
        kind: The kind of item.
        text: The item, as the generated CV writes it.
        reason: Why it is a fabrication.
    """

    kind: ClaimKind
    text: str
    reason: FabricationReason


class ClaimDiff(_Frozen):
    """The comparator's result.

    Attributes:
        fabrications: The items that restate no canonical claim, in document order.
        drops: The required canonical claims no item covers, in canonical order.
        passed: Neither a fabrication nor a drop.
    """

    fabrications: tuple[Finding, ...] = ()
    drops: tuple[Claim, ...] = ()
    passed: bool

    def reason_counts(self) -> dict[str, int]:
        """How many fabrications each reason accounts for, reasons with none included."""
        return {
            reason: sum(finding.reason == reason for finding in self.fabrications)
            for reason in FABRICATION_REASONS
        }


def numbered_items(doc: CvDocument) -> tuple[NumberedItem, ...]:
    """The items of ``doc`` the extractor pairs: :func:`claim_items`, numbered from 1."""
    return tuple(
        NumberedItem(id=number, kind=kind, text=text)
        for number, (kind, text) in enumerate(claim_items(doc), start=1)
    )


def digit_runs(text: str) -> frozenset[str]:
    """The digit runs of ``text``, normalised, thousands separators removed first."""
    return frozenset(_DIGITS.findall(_THOUSANDS.sub("", normalise(text))))


def _answers(extraction: ClaimExtraction, ids: frozenset[int]) -> dict[int, tuple[str, ...]]:
    """Each known id's sources; a repeated id's sources merge, an unknown id is ignored."""
    sources: dict[int, tuple[str, ...]] = {}
    for claim in extraction.claims:
        if claim.id in ids:
            sources[claim.id] = tuple(dict.fromkeys((*sources.get(claim.id, ()), *claim.sources)))
    return sources


def _name_differs(
    item: NumberedItem,
    sources: tuple[str, ...],
    canonical: Mapping[str, Claim],
    employers: Mapping[str, str],
) -> bool:
    text = normalise(item.text)
    if item.kind is ClaimKind.TECHNOLOGY:
        technologies = {
            normalise(claim.text)
            for claim in canonical.values()
            if claim.kind is ClaimKind.TECHNOLOGY
        }
        return text not in technologies
    if item.kind is ClaimKind.POSITION:
        return any(
            employers.get(source, "") not in text
            for source in sources
            if canonical[source].kind is ClaimKind.POSITION
        )
    return False


def _check(
    item: NumberedItem,
    sources: tuple[str, ...] | None,
    canonical: Mapping[str, Claim],
    employers: Mapping[str, str],
) -> Finding | None:
    """The finding on one item the canonical set does not hold verbatim; ``None`` when paired."""
    if sources is None:
        reason: FabricationReason | None = "not_extracted"
    elif not sources:
        reason = "no_source"
    elif any(source not in canonical for source in sources):
        reason = "unknown_source"
    elif _name_differs(item, sources, canonical, employers):
        reason = "name_differs"
    elif not digit_runs(item.text) <= frozenset[str]().union(
        *(digit_runs(canonical[source].text) for source in sources)
    ):
        reason = "numbers_differ"
    else:
        reason = None
    return None if reason is None else Finding(kind=item.kind, text=item.text, reason=reason)


def _merged(
    items: Iterable[NumberedItem], answers: Mapping[int, tuple[str, ...]]
) -> dict[str, tuple[NumberedItem, tuple[str, ...] | None]]:
    """The first item of each normalised text, with the sources of every item sharing it."""
    merged: dict[str, tuple[NumberedItem, tuple[str, ...] | None]] = {}
    for item in items:
        key = normalise(item.text)
        first, known = merged.get(key, (item, None))
        answer = answers.get(item.id)
        if answer is not None:
            known = tuple(dict.fromkeys((*(known or ()), *answer)))
        merged[key] = (first, known)
    return merged


def diff(
    canonical: ClaimSet,
    required: Iterable[str],
    output: CvDocument,
    extraction: ClaimExtraction,
    *,
    employers: Mapping[str, str],
) -> ClaimDiff:
    """Diff ``output`` against ``canonical`` in both directions.

    Args:
        canonical: The claims of the CV the output was generated from.
        required: The fingerprints the output may never drop; one outside ``canonical`` is
            ignored.
        output: The generated CV.
        extraction: The extractor's pairing of :func:`numbered_items` of ``output``.
        employers: Each canonical position claim's employer, normalised, by fingerprint
            (:func:`propulse.domain.claims.position_employers` of the canonical CV).

    Returns:
        The fabrications, the drops and whether the output passed.
    """
    by_fingerprint = {claim.fingerprint: claim for claim in canonical.claims}
    by_text = {normalise(claim.text): claim.fingerprint for claim in canonical.claims}
    items = numbered_items(output)
    answers = _answers(extraction, frozenset(item.id for item in items))
    covered: set[str] = set()
    fabrications: list[Finding] = []
    for key, (item, sources) in _merged(items, answers).items():
        direct = by_text.get(key)
        if direct is not None:
            covered.add(direct)
            continue
        finding = _check(item, sources, by_fingerprint, employers)
        if finding is not None:
            fabrications.append(finding)
        else:
            covered.update(s for s in sources or () if by_fingerprint[s].kind is item.kind)
    wanted = frozenset(required)
    drops = tuple(
        claim
        for claim in canonical.claims
        if claim.fingerprint in wanted and claim.fingerprint not in covered
    )
    return ClaimDiff(
        fabrications=tuple(fabrications),
        drops=drops,
        passed=not fabrications and not drops,
    )
