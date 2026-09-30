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

Drafted answers (retro 3, S1) go through the same per-item rules, one sentence at a time.
:func:`sentence_items` numbers the sentences of every answer (split by
:func:`propulse.domain.tone.sentences`), each tagged with its field; the extractor answers each
id with whether it is an **experience claim** (something asserted about the candidate: an
employer, a role, a project, a technology used, a skill, a result or number, a credential, a
language) and the fingerprints it restates. :func:`diff_answers` reports every experience
sentence the canonical set does not hold verbatim and that is ``not_extracted``, has
``no_source``, an ``unknown_source``, ``numbers_differ`` or ``name_differs`` (a proper name the
extractor lists for it, or a well-known cloud or platform name of :data:`WELL_KNOWN_NAMES`, that
the CV's text does not hold, even when its sources are valid), as an invented claim. A
sentence that is not an experience claim (motivation, a stated preference, a fact about the
employer or the role) is not checked, and nothing is a drop: an answer need not repeat any
claim. The extractor's ``experience: false`` has a backstop in code: a first-person sentence
(``I``, ``we``, ``my``, ``our`` and their French forms) that holds a digit run or names an
employer or a technology of the canonical set is an experience claim whatever the extractor says.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.claims import Claim, ClaimKind, ClaimSet, claim_entries, claim_items
from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise
from propulse.domain.tone import sentences

COMPARATOR_VERSION: Final = "claim-diff-2"
"""Folded into the adaptation's config version: a new comparator makes every adaptation stale."""

ANSWER_COMPARATOR_VERSION: Final = "answer-diff-3"
"""Folded into the answers stage's config version: a new answer diff makes every draft stale."""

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
    text: str,
    kind: ClaimKind,
    sources: tuple[str, ...],
    canonical: Mapping[str, Claim],
    employers: Mapping[str, str],
) -> bool:
    normalised = normalise(text)
    if kind is ClaimKind.TECHNOLOGY:
        technologies = {
            normalise(claim.text)
            for claim in canonical.values()
            if claim.kind is ClaimKind.TECHNOLOGY
        }
        return normalised not in technologies
    if kind is ClaimKind.POSITION:
        return any(
            employers.get(source, "") not in normalised
            for source in sources
            if canonical[source].kind is ClaimKind.POSITION
        )
    return False


def _names(text: str, name: str) -> bool:
    """Whether normalised ``text`` holds normalised ``name`` as whole words."""
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


def _reason(
    text: str,
    kind: ClaimKind | None,
    sources: tuple[str, ...] | None,
    canonical: Mapping[str, Claim],
    employers: Mapping[str, str],
    entry_digits: Mapping[str, frozenset[str]] | None = None,
) -> FabricationReason | None:
    """Why an item the canonical set does not hold verbatim is invented; ``None`` when paired.

    ``kind`` is ``None`` for an answer's sentence, whose names :func:`diff_answers` checks
    against the CV's text instead. ``entry_digits`` (answers only) adds, per source, the digit
    runs of the CV entry the claim was derived from (:func:`entry_digit_runs`).
    """
    if sources is None:
        return "not_extracted"
    if not sources:
        return "no_source"
    if any(source not in canonical for source in sources):
        return "unknown_source"
    if kind is not None and _name_differs(text, kind, sources, canonical, employers):
        return "name_differs"
    extra = {} if entry_digits is None else entry_digits
    if not digit_runs(text) <= frozenset[str]().union(
        *(digit_runs(canonical[source].text) | extra.get(source, frozenset()) for source in sources)
    ):
        return "numbers_differ"
    return None


def _check(
    item: NumberedItem,
    sources: tuple[str, ...] | None,
    canonical: Mapping[str, Claim],
    employers: Mapping[str, str],
) -> Finding | None:
    """The finding on one item the canonical set does not hold verbatim; ``None`` when paired."""
    reason = _reason(item.text, item.kind, sources, canonical, employers)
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


class SentenceItem(_Frozen):
    """One sentence of a drafted answer, as the extractor receives it.

    Attributes:
        id: The sentence's number, from 1, across every answer in order.
        field: The label of the field whose answer holds it.
        text: The sentence, as the answer writes it.
    """

    id: int
    field: str
    text: str


class SentenceClaim(_Frozen):
    """The extractor's reading of one numbered sentence.

    Attributes:
        id: The sentence's number.
        experience: Whether it asserts something about the candidate.
        sources: The fingerprints of the canonical claims it restates; empty when none.
        names: Every proper name it holds (technology, employer, product, cloud,
            certification, framework), as it writes them.
    """

    id: int
    experience: bool
    sources: tuple[str, ...] = ()
    names: tuple[str, ...] = ()


class SentenceExtraction(_Frozen):
    """What the ``CLAIM_EXTRACTOR`` role answers on drafted answers: one reading per sentence.

    Attributes:
        claims: The readings.
    """

    claims: tuple[SentenceClaim, ...] = Field(default=())


class InventedClaim(_Frozen):
    """One experience sentence of an answer that restates no fact of the CV.

    Attributes:
        text: The sentence, as the answer writes it.
        reason: Why it is invented.
    """

    text: str
    reason: FabricationReason


class AnswerFinding(_Frozen):
    """One invented claim, with the field whose answer holds it.

    Attributes:
        field: The field's label.
        claim: The sentence and its reason.
    """

    field: str
    claim: InventedClaim


class AnswerClaimDiff(_Frozen):
    """The comparator's result on drafted answers.

    Attributes:
        findings: The invented claims, in sentence order.
        passed: No sentence is an invented claim.
    """

    findings: tuple[AnswerFinding, ...] = ()
    passed: bool

    def for_field(self, field: str) -> tuple[InventedClaim, ...]:
        """The invented claims of ``field``'s answer, in order."""
        return tuple(finding.claim for finding in self.findings if finding.field == field)

    def reason_counts(self) -> dict[str, int]:
        """How many invented claims each reason accounts for, reasons with none included."""
        return {
            reason: sum(finding.claim.reason == reason for finding in self.findings)
            for reason in FABRICATION_REASONS
        }


_FIRST_PERSON: Final = re.compile(
    r"(?<!\w)(?:i|we|my|our|je|nous|mon|ma|mes|notre|nos)(?!\w)|(?<!\w)j'"
)
"""A first-person word, on normalised text (curly apostrophes are straight there)."""


def _asserts_experience(text: str, canonical: Iterable[Claim], employers: Iterable[str]) -> bool:
    """The backstop: a first-person sentence holding a digit run, a known employer or technology."""
    normalised = normalise(text)
    if _FIRST_PERSON.search(normalised) is None:
        return False
    technologies = (
        normalise(claim.text) for claim in canonical if claim.kind is ClaimKind.TECHNOLOGY
    )
    return bool(digit_runs(text)) or any(
        _names(normalised, name) for name in (*employers, *technologies)
    )


WELL_KNOWN_NAMES: Final[tuple[str, ...]] = (
    "AWS",
    "Azure",
    "GCP",
    "Google Cloud",
    "OCI",
    "Oracle Cloud",
    "Snowflake",
    "Databricks",
    "Salesforce",
    "SAP",
)
"""Cloud and platform names checked against the CV's text whatever the extractor lists."""
_NAME_SEPARATOR: Final = re.compile(r"[^\w+#]+")


def name_form(text: str) -> str:
    """``text`` normalised for name matching: :func:`normalise`, punctuation and dashes as spaces.

    ``+`` and ``#`` are kept (``C++``, ``C#``).
    """
    return _NAME_SEPARATOR.sub(" ", normalise(text)).strip()


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def cv_name_text(doc: CvDocument) -> str:
    """Every text of ``doc``, in :func:`name_form`: the names an answer may state."""
    return " | ".join(name_form(text) for text in _strings(doc.model_dump(mode="json")))


def _holds_name(text: str, name: str) -> bool:
    """Whether ``text`` (in name form) holds ``name`` (in name form) as whole words."""
    return bool(name) and re.search(rf"(?<![\w+#]){re.escape(name)}(?![\w+#])", text) is not None


def _unknown_name(text: str, names: Iterable[str], cv_text: str) -> bool:
    """A name the sentence holds, listed or well known, that the CV's text does not hold."""
    sentence = name_form(text)
    listed = (name_form(name) for name in (*names, *WELL_KNOWN_NAMES))
    return any(_holds_name(sentence, name) and not _holds_name(cv_text, name) for name in listed)


def entry_digit_runs(doc: CvDocument) -> dict[str, frozenset[str]]:
    """The digit runs of the CV entry each claim of ``doc`` was derived from, by fingerprint.

    An answer may state what the entry states beyond the claim's own text: a certification's
    or a degree's years, a position's dates. Deterministic, from the document only.
    """
    return {key: digit_runs(entry) for key, entry in claim_entries(doc).items()}


def sentence_items(answers: Iterable[tuple[str, str]]) -> tuple[SentenceItem, ...]:
    """The sentences of ``answers`` (``(field, text)`` pairs), numbered from 1 across them all."""
    split = ((field, sentence) for field, text in answers for sentence in sentences(text))
    return tuple(
        SentenceItem(id=number, field=field, text=text)
        for number, (field, text) in enumerate(split, start=1)
    )


type Reading = tuple[bool, tuple[str, ...], tuple[str, ...]]
"""An id's merged reading: experience, sources, names."""


def _readings(extraction: SentenceExtraction, ids: frozenset[int]) -> dict[int, Reading]:
    """Each known id's reading; an unknown id is ignored.

    A repeated id is an experience claim when any of its readings says so; its sources and its
    names merge.
    """
    readings: dict[int, Reading] = {}
    for claim in extraction.claims:
        if claim.id in ids:
            experience, sources, names = readings.get(claim.id, (False, (), ()))
            readings[claim.id] = (
                experience or claim.experience,
                tuple(dict.fromkeys((*sources, *claim.sources))),
                tuple(dict.fromkeys((*names, *claim.names))),
            )
    return readings


def diff_answers(
    canonical: ClaimSet,
    items: Iterable[SentenceItem],
    extraction: SentenceExtraction,
    *,
    employers: Mapping[str, str],
    entry_digits: Mapping[str, frozenset[str]] | None = None,
    cv_text: str = "",
) -> AnswerClaimDiff:
    """Report every experience sentence of ``items`` that restates no fact of ``canonical``.

    Args:
        canonical: The claims of the CV version the answers' adaptation was built from.
        items: The numbered sentences of the answers (:func:`sentence_items`).
        extraction: The extractor's reading of ``items``.
        employers: Each canonical position claim's employer, normalised, by fingerprint
            (:func:`propulse.domain.claims.position_employers` of the canonical CV).
        entry_digits: The digit runs of each claim's CV entry (:func:`entry_digit_runs` of the
            canonical CV): a number an answer states is supported by its sources' texts or
            their entries.
        cv_text: The canonical CV's text in name form (:func:`cv_name_text`): a name an
            experience sentence holds must appear there, else ``name_differs``.

    Returns:
        The invented claims, in sentence order. A sentence the canonical set holds verbatim
        passes; one missing from the extraction is ``not_extracted``; one read as no experience
        claim is not checked, unless the first-person backstop says it is one.
    """
    by_fingerprint = {claim.fingerprint: claim for claim in canonical.claims}
    by_text = frozenset(normalise(claim.text) for claim in canonical.claims)
    numbered = tuple(items)
    readings = _readings(extraction, frozenset(item.id for item in numbered))
    findings: list[AnswerFinding] = []
    for item in numbered:
        reading = readings.get(item.id)
        if normalise(item.text) in by_text:
            continue
        exempt = reading is not None and not reading[0]
        if exempt and not _asserts_experience(item.text, canonical.claims, employers.values()):
            continue
        sources = None if reading is None else reading[1]
        names = () if reading is None else reading[2]
        reason = _reason(item.text, None, sources, by_fingerprint, employers, entry_digits)
        if reason is None and _unknown_name(item.text, names, cv_text):
            reason = "name_differs"
        if reason is not None:
            claim = InventedClaim(text=item.text, reason=reason)
            findings.append(AnswerFinding(field=item.field, claim=claim))
    return AnswerClaimDiff(findings=tuple(findings), passed=not findings)
