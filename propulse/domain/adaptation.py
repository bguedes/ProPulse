"""The single-prompt CV adaptation of story 3.1 (FR-4 thin slice, AD-8, AD-31).

:class:`AdaptInputs` names everything an adaptation depends on, so the run key follows each of
them, ``target_language`` included. :class:`NewAdaptation` is one run's result before the
store dates it; :class:`Adaptation` is the stored row. An Offer's current adaptation is its
latest row.

A run whose every attempt failed a blocking gate, the claim gate (story 3.4) or the language
gate (story 3.6), is stored apart, as a :class:`NewRejection`: the ungated CV, its findings and
its detected language, never exported. A run whose attempts passed both blocking gates but never
the tone gate (story 3.5) or the keyword gate (story 3.6) is stored as an adaptation carrying its
``tone_violations`` and ``missing_keywords``: exportable, and shown flagged.

The header is Bruno's own: :func:`keep_header` puts the source CV's header back on the model's
document, so a name, a contact or a headline is never rewritten.

Every adaptation names its ``source`` (story 4.3b): ``baseline`` for the single-prompt stage's,
``ensemble`` for an Ensemble winner adopted under the same cache key, which then also names the
stored Ensemble run and the winning adapter. A candidate Bruno chose over the Judge's pick (story
4.5) is adopted the same way, marked ``ensemble_overridden``.
"""

import json
from collections.abc import Iterable
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from propulse.domain.claim_diff import ClaimDiff, Finding
from propulse.domain.claims import Claim
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.inputs import InputVersion
from propulse.domain.offers import Hydration, Offer, TargetLanguage
from propulse.domain.run_keys import stage_run_key
from propulse.domain.tone import ToneVerdict, ToneViolation

STAGE: Final = "adapt"
type AdaptationSource = Literal["baseline", "ensemble"]
"""Who wrote an adaptation: the single-prompt stage, or the Ensemble's winner (story 4.3b)."""
type EnsembleWinner = Literal["ats", "recruiter", "balanced"]
"""The adapter an adopted Ensemble winner came from: an ``EnsembleAdapter`` value."""
BASELINE: Final = "baseline"
ENSEMBLE: Final = "ensemble"
HYDRATED: Final[frozenset[Hydration]] = frozenset({"pasted", "driven"})
_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"


def is_hydrated(offer: Offer) -> bool:
    """Whether ``offer`` carries its full text: ``pasted`` or ``driven``, with a description."""
    return offer.hydration in HYDRATED and bool((offer.description or "").strip())


class AdaptInputs(BaseModel):
    """Everything an adaptation depends on, hashed into the run key (AD-8).

    Attributes:
        offer_id: The Offer.
        title: Its title.
        company: Its company.
        description: Its full text.
        target_language: ``en`` or ``fr``, from its Score.
        cv_version: The CV input version adapted.
        cv_document: That version's canonical CV.
        required_claims: The fingerprints of its claims the adaptation may never drop, sorted.
        keywords: The Offer's matched keywords the CV holds, which the adapted CV must surface
            in its opening sections (story 3.6), in the Scorer's order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: UUID
    title: str
    company: str
    description: str
    target_language: TargetLanguage
    cv_version: int
    cv_document: CvDocument
    required_claims: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()

    @classmethod
    def of(
        cls,
        offer: Offer,
        *,
        target_language: TargetLanguage,
        cv: InputVersion,
        required_claims: Iterable[str] = (),
        keywords: Iterable[str] = (),
    ) -> "AdaptInputs":
        """The inputs of adapting ``cv`` to ``offer``, whose full text must be present.

        Raises:
            ValueError: ``offer`` has no description.
        """
        if offer.description is None:
            raise ValueError("the Offer has no description")
        return cls(
            offer_id=offer.id,
            title=offer.title,
            company=offer.company,
            description=offer.description,
            target_language=target_language,
            cv_version=cv.version,
            cv_document=cv.cv_document,
            required_claims=tuple(sorted(required_claims)),
            keywords=tuple(keywords),
        )

    def input_hash(self) -> str:
        """The short hash of the canonical JSON (sorted keys, no whitespace)."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return short_hash(canonical)


def run_key(offer_id: UUID, input_hash: str, config: str) -> str:
    """``short_hash("adapt" | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(STAGE, offer_id, input_hash, config)


def keep_header(adapted: CvDocument, source: CvDocument) -> CvDocument:
    """``adapted`` with the header of ``source``, verbatim."""
    return adapted.model_copy(update={"header": source.header})


class GatedAttempt(BaseModel):
    """One adaptation attempt's output, its header restored, and the four gates' verdicts.

    The claim and language gates block; the tone and keyword gates flag (stories 3.4-3.6).

    Attributes:
        output: The adapted CV.
        verdict: The claim check's verdict.
        tone: The tone gate's verdict.
        missing: The keywords absent from the opening sections.
        detected: The language detected, when it is not the target.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    output: CvDocument
    verdict: ClaimDiff
    tone: ToneVerdict
    missing: tuple[str, ...] = ()
    detected: TargetLanguage | None = None

    @property
    def usable(self) -> bool:
        """Whether the attempt passed both blocking gates: claims and language."""
        return self.verdict.passed and self.detected is None

    @property
    def flagged(self) -> bool:
        """Whether a flagging gate, tone or keywords, failed."""
        return not self.tone.passed or bool(self.missing)

    @property
    def flag_count(self) -> int:
        """How many tone violations and missing keywords the attempt carries."""
        return len(self.tone.violations) + len(self.missing)

    @property
    def passed(self) -> bool:
        """Whether the attempt passed all four gates."""
        return self.usable and not self.flagged


class NewAdaptation(BaseModel):
    """One adaptation run's result, before the store dates it.

    Attributes:
        run_key: This run's key; unique.
        cache_key: The key of its inputs and configuration: equal to ``run_key`` except for a
            forced re-run of inputs already adapted.
        offer_id: The Offer.
        cv_document: The adapted CV.
        target_language: The language it is written in.
        cv_version: The CV input version adapted.
        prompt_version: The short hash of the prompt text.
        tone_violations: The tone gate's violations on the stored CV; empty when it passed.
        missing_keywords: The keywords absent from the stored CV's opening sections; empty
            when the keyword gate passed.
        source: ``baseline`` for the single-prompt stage's, ``ensemble`` for an adopted
            Ensemble winner (story 4.3b).
        ensemble_run_id: The stored Ensemble run the winner came from; set exactly when the
            source is ``ensemble``.
        ensemble_winner: The winning adapter; set exactly when the source is ``ensemble``. For an
            override (story 4.5), the adapter Bruno chose.
        ensemble_overridden: Whether Bruno chose this candidate over the Judge's winner (story
            4.5); only for an Ensemble source. An override back to the Judge's pick is not.
        ensemble_unjudged: Whether Bruno chose this candidate on a run whose Judge gave no
            decision (story 4.5); only for an Ensemble source, never with
            ``ensemble_overridden``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_key: str = Field(pattern=_KEY_PATTERN)
    cache_key: str = Field(pattern=_KEY_PATTERN)
    offer_id: UUID
    cv_document: CvDocument
    target_language: TargetLanguage
    cv_version: int = Field(gt=0)
    prompt_version: str
    tone_violations: tuple[ToneViolation, ...] = ()
    missing_keywords: tuple[str, ...] = ()
    source: AdaptationSource = BASELINE
    ensemble_run_id: UUID | None = None
    ensemble_winner: EnsembleWinner | None = None
    ensemble_overridden: bool = False
    ensemble_unjudged: bool = False

    @model_validator(mode="after")
    def _ensemble_names_its_run(self) -> Self:
        adopted = self.source == ENSEMBLE
        if adopted != (self.ensemble_run_id is not None) or adopted != (
            self.ensemble_winner is not None
        ):
            raise ValueError("an Ensemble winner names its run and its adapter, and only it")
        if (self.ensemble_overridden or self.ensemble_unjudged) and not adopted:
            raise ValueError("only an Ensemble candidate can be chosen over the Judge's pick")
        if self.ensemble_overridden and self.ensemble_unjudged:
            raise ValueError("a candidate chosen without a Judge winner overrules no pick")
        return self

    @property
    def flagged(self) -> bool:
        """Whether a flagging gate, tone or keywords, failed on the stored CV."""
        return bool(self.tone_violations or self.missing_keywords)

    @property
    def adopted(self) -> bool:
        """Whether it is an Ensemble winner (story 4.3b)."""
        return self.source == ENSEMBLE

    @property
    def chosen(self) -> bool:
        """Whether Bruno chose it over the Judge's winner or without one (story 4.5)."""
        return self.ensemble_overridden or self.ensemble_unjudged


class Adaptation(NewAdaptation):
    """A stored adaptation run.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str


class NewRejection(BaseModel):
    """A run whose every attempt failed a blocking gate, before the store dates it.

    Never exported: the export reads only adaptations. The last attempt failed the claim gate,
    the language gate or both: ``findings`` and ``drops`` are then empty for a language-only
    rejection, and ``detected_language`` is ``None`` for a claims-only one.

    Attributes:
        run_key: This run's key; unique.
        cache_key: The key of its inputs and configuration.
        offer_id: The Offer.
        cv_document: The last attempt's CV, ungated, its header restored.
        findings: That attempt's fabrications.
        drops: The required claims that attempt dropped.
        target_language: The language it should have been written in.
        cv_version: The CV input version adapted.
        prompt_version: The short hash of the adapter's prompt text.
        detected_language: The language that attempt was detected in, when it was not
            ``target_language``; ``None`` when the language gate passed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_key: str = Field(pattern=_KEY_PATTERN)
    cache_key: str = Field(pattern=_KEY_PATTERN)
    offer_id: UUID
    cv_document: CvDocument
    findings: tuple[Finding, ...] = ()
    drops: tuple[Claim, ...] = ()
    target_language: TargetLanguage
    cv_version: int = Field(gt=0)
    prompt_version: str
    detected_language: TargetLanguage | None = None

    @property
    def claims_failed(self) -> bool:
        """Whether the rejected attempt failed the claim gate."""
        return bool(self.findings or self.drops)


class Rejection(NewRejection):
    """A stored rejection.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str
