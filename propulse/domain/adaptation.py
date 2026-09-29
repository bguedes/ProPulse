"""The single-prompt CV adaptation of story 3.1 (FR-4 thin slice, AD-8, AD-31).

:class:`AdaptInputs` names everything an adaptation depends on, so the run key follows each of
them, ``target_language`` included. :class:`NewAdaptation` is one run's result before the
store dates it; :class:`Adaptation` is the stored row. An Offer's current adaptation is its
latest row.

A run whose every attempt failed the claim gate (story 3.4) is stored apart, as a
:class:`NewRejection`: the ungated CV and its findings, never exported. A run whose attempts
passed the claim gate but never the tone gate (story 3.5) is stored as an adaptation carrying
its ``tone_violations``: exportable, and shown flagged.

The header is Bruno's own: :func:`keep_header` puts the source CV's header back on the model's
document, so a name, a contact or a headline is never rewritten.
"""

import json
from collections.abc import Iterable
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.claim_diff import Finding
from propulse.domain.claims import Claim
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.inputs import InputVersion
from propulse.domain.offers import Hydration, Offer, TargetLanguage
from propulse.domain.run_keys import stage_run_key
from propulse.domain.tone import ToneViolation

STAGE: Final = "adapt"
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

    @classmethod
    def of(
        cls,
        offer: Offer,
        *,
        target_language: TargetLanguage,
        cv: InputVersion,
        required_claims: Iterable[str] = (),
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


class Adaptation(NewAdaptation):
    """A stored adaptation run.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str


class NewRejection(BaseModel):
    """A run whose every attempt failed the claim gate, before the store dates it.

    Never exported: the export reads only adaptations.

    Attributes:
        run_key: This run's key; unique.
        cache_key: The key of its inputs and configuration.
        offer_id: The Offer.
        cv_document: The last attempt's CV, ungated, its header restored.
        findings: That attempt's fabrications.
        drops: The required claims that attempt dropped.
        target_language: The language it is written in.
        cv_version: The CV input version adapted.
        prompt_version: The short hash of the adapter's prompt text.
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


class Rejection(NewRejection):
    """A stored rejection.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str
