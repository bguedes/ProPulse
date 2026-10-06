"""The Application Brief's read (story 3.9A, FR-7): everything the Brief shows, in one read.

:class:`BriefView` is an API-only projection built from the store alone, so the Brief works
offline once generation is done. Each model-produced part carries a :class:`ModelMarker`: the
provider and model that produced it, read from the cost ledger, and whether that model runs on
the host (``local``) or not (``hosted``); ``None`` when the ledger holds no row for it.

:func:`is_complete` is the rule of the Brief's completeness: the latest job finished with the
CV adaptation ``ok`` and its answers stage ``ok`` (which it also is when no open question needed
an answer), or no job exists; and, either way, a current passed adaptation and, when the Offer
has open questions, a current draft are stored, so a stale package is never complete.

A marker's ``locality`` is ``local`` for ``ollama`` and ``lmstudio``, and for an
``openai_compatible`` endpoint whose base URL host is ``localhost``, a loopback address or
``host.docker.internal``; ``hosted`` otherwise.
"""

from collections.abc import Collection
from ipaddress import ip_address
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from propulse.domain.adaptation import AdaptationSource
from propulse.domain.answers import AnswerView
from propulse.domain.applications import ApplicationStatus
from propulse.domain.ats import AtsTarget
from propulse.domain.cost import Producer
from propulse.domain.cv import CvDocument
from propulse.domain.cv_structure import SectionRegularity
from propulse.domain.form_keys import FormReadability
from propulse.domain.jobs import Job, JobResult, JobStatus, JobSummary
from propulse.domain.llm import LOCAL_PROVIDERS
from propulse.domain.offers import Hydration, ScoreBand, TargetLanguage
from propulse.domain.prefill import PrefillOutcome, PrefillReadiness
from propulse.domain.prefill_press import PrefillReview, PrefillStep
from propulse.domain.sent_question import SentQuestion
from propulse.domain.tone import ToneViolation

type Locality = Literal["local", "hosted"]

LOCAL_PROVIDER_NAMES: Final = frozenset(provider.value for provider in LOCAL_PROVIDERS)
"""The ledger's names of the providers that run on the host: ``ollama`` and ``lmstudio``."""
LOCAL_HOST_NAMES: Final = frozenset({"localhost", "host.docker.internal"})
"""The host names of an endpoint on this machine, beside the loopback addresses."""
OK: Final = "ok"


def is_local_host(host: str) -> bool:
    """Whether ``host`` (an endpoint's base URL host) is this machine.

    ``localhost`` (and its subdomains), ``host.docker.internal`` and any loopback address.
    """
    name = host.strip().strip("[]").rstrip(".").lower()
    if name in LOCAL_HOST_NAMES or name.endswith(".localhost"):
        return True
    try:
        return ip_address(name).is_loopback
    except ValueError:
        return False


def locality(producer: Producer, local_endpoints: Collection[str] = ()) -> Locality:
    """``local`` for ``ollama``, ``lmstudio`` or an endpoint on this machine, else ``hosted``.

    Args:
        producer: Who produced the run.
        local_endpoints: The names of the ``providers.toml`` endpoints whose base URL host is
            this machine (:func:`is_local_host`).
    """
    if producer.provider in LOCAL_PROVIDER_NAMES:
        return "local"
    return "local" if producer.endpoint in local_endpoints else "hosted"


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelMarker(_Part):
    """The provider and model that produced a part of the Brief.

    Attributes:
        provider: The ledger's provider name, for example ``ollama`` or ``anthropic``.
        model: The provider's model name.
        locality: ``local`` for ``ollama``, ``lmstudio`` and an endpoint on this machine,
            ``hosted`` otherwise.
    """

    provider: str
    model: str
    locality: Locality

    @classmethod
    def of(cls, producer: Producer, local_endpoints: Collection[str] = ()) -> "ModelMarker":
        """The marker of ``producer``, its locality derived (:func:`locality`)."""
        return cls(
            provider=producer.provider,
            model=producer.model,
            locality=locality(producer, local_endpoints),
        )


class BriefScore(_Part):
    """The Offer's Score and its rationale.

    Attributes:
        score: The Score, 0 to 100.
        band: Its band.
        rationale: The Scorer's rationale.
        matched: What the Offer matches.
        missed: What it misses.
        target_language: The language every document is written in.
        marker: The Scorer's model; ``None`` without a ledger row.
    """

    score: int
    band: ScoreBand
    rationale: str
    matched: tuple[str, ...]
    missed: tuple[str, ...]
    target_language: TargetLanguage
    marker: ModelMarker | None = None


class BriefCv(_Part):
    """The current adaptation, as the package page would show it.

    Attributes:
        cv_document: The adapted CV, structured.
        target_language: The language it is written in.
        created_at: When it was stored.
        tone_violations: The tone rules it breaks; empty when it passed the tone gate.
        missing_keywords: The matched keywords its opening lacks.
        section_regularity: The standard structure checks' result.
        marker: The model that wrote it: the CV adapter's for the baseline, the winning
            adapter's for an Ensemble winner; ``None`` without a ledger row.
        package_url: The package page.
        package_version: The Offer's latest frozen package version (story 3.10B); ``None``
            before its first copy or when the snapshots cannot be read.
        source: ``baseline`` for the single-prompt adaptation, ``ensemble`` for the Judge's
            winner (story 4.3b).
        ensemble_fallback: Why the Ensemble gave no CV, so the baseline stayed; ``None``
            otherwise, and always for an Ensemble winner.
        overridden: Whether it is the candidate Bruno chose over the Judge's winner (story
            4.5); only for an Ensemble source.
        unjudged: Whether it is the candidate Bruno chose on a run whose Judge gave no decision
            (story 4.5); only for an Ensemble source, never with ``overridden``.
    """

    cv_document: CvDocument
    target_language: TargetLanguage
    created_at: str
    tone_violations: tuple[ToneViolation, ...] = ()
    missing_keywords: tuple[str, ...] = ()
    section_regularity: SectionRegularity
    marker: ModelMarker | None = None
    package_url: str
    package_version: int | None = Field(default=None, ge=1)
    source: AdaptationSource = "baseline"
    ensemble_fallback: str | None = None
    overridden: bool = False
    unjudged: bool = False

    @model_validator(mode="after")
    def _no_fallback_for_a_winner(self) -> Self:
        if self.source == "ensemble" and self.ensemble_fallback is not None:
            raise ValueError("an Ensemble winner carries no fallback")
        if (self.overridden or self.unjudged) and self.source != "ensemble":
            raise ValueError("only an Ensemble candidate can be chosen over the Judge's pick")
        if self.overridden and self.unjudged:
            raise ValueError("a candidate chosen without a Judge winner overrules no pick")
        return self


class BriefRejection(_Part):
    """The current key's rejection, when no adaptation passed under it.

    Attributes:
        claims_failed: The rejected attempt failed the claim gate.
        detected_language: The language it was detected in, when not the target.
        findings: How many fabrications it held.
        drops: How many required claims it dropped.
        package_url: The package page, which quotes them.
    """

    claims_failed: bool
    detected_language: TargetLanguage | None = None
    findings: int
    drops: int
    package_url: str


class BriefAnswers(_Part):
    """The drafted answers merged with Bruno's edits, as the Offer detail answers them.

    Attributes:
        views: One per open question, then one per edit of a field no longer asked.
        marker: The answer drafter's model of the latest draft; ``None`` without a draft or a
            ledger row.
    """

    views: tuple[AnswerView, ...] = ()
    marker: ModelMarker | None = None


class BriefJob(_Part):
    """The Offer's latest generation job.

    Attributes:
        job_id: Its id.
        status: Where it stands.
        result: How it ended, once finished: the CV adaptation's status.
        summary: The stages' counts and the answers stage's result.
    """

    job_id: UUID
    status: JobStatus
    result: JobResult | None = None
    summary: JobSummary = JobSummary()

    @classmethod
    def of(cls, job: Job) -> "BriefJob":
        """The Brief's form of ``job``."""
        return cls(job_id=job.id, status=job.status, result=job.result, summary=job.summary)


class BriefSubmitted(_Part):
    """What Bruno recorded as submitted (story 3.11).

    Attributes:
        package_version: The frozen package version he submitted.
        at: When he marked it; UTC ISO-8601 with a trailing ``Z``.
    """

    package_version: int = Field(ge=1)
    at: str


class BriefApplication(_Part):
    """The Offer's Application, as the Brief's footer states it (story 3.11).

    Attributes:
        status: Where it stands.
        submitted: Its ``mark_submitted`` transition; ``None`` before it was marked.
        package_version: Its latest frozen package version, whether or not a current CV
            exists (Epic 3 retro, S3); ``None`` before its first copy or when the snapshots
            cannot be read.
    """

    status: ApplicationStatus
    submitted: BriefSubmitted | None = None
    package_version: int | None = Field(default=None, ge=1)


class BriefView(_Part):
    """Everything the Application Brief shows, read from the store alone.

    Attributes:
        display_no: The Offer's number.
        title: Its title.
        company: Its company.
        location: Its location, when stated.
        hydration: How much of its text is known.
        apply_url: Its apply URL, when known; never fetched.
        score: Its Score; ``None`` when unscored or unreadable.
        cv: The current adaptation; ``None`` without a passed one under the current key.
        rejection: The current key's rejection, when no adaptation passed under it.
        answers: The merged answers; ``None`` before any draft or edit, for an Offer not
            hydrated, or when they cannot be read.
        field_list: The fields the form asks for, filled from the confirmed CV: observed when a
            read of the form is stored, else anticipated (story 6.4); ``source`` says which.
        form_readability: Whether the form may be read on request, else the closed reason
            (story 6.4); the server computes it and the frontend re-derives nothing.
        job: The latest generation job; ``None`` without one or when it cannot be read.
        complete: Whether the package is complete (:func:`is_complete`).
        application: The Offer's Application and what was marked submitted (story 3.11);
            ``None`` for an Offer not hydrated, or when it cannot be read.
        prefill_readiness: Whether ``Pré-remplir le formulaire`` may run, else the closed
            reason (story 6.5); the server computes it and the frontend re-derives nothing;
            ``None`` when the Brief is read without the pre-fill reader.
        latest_prefill: The Application's latest pre-fill outcome (story 6.5); ``None`` before
            the first, or when it cannot be read.
        answers_stale: An asked, unedited answer shows a draft made for another language or
            other questions (Copy Package's ``answers_stale``): the Brief offers
            ``Régénérer les réponses`` (story 9.2).
        prefill_step: Which pre-fill button shows (story 9.5): ``read_then_fill``
            (``Pré-remplir``) or ``fill`` (``Remplir le formulaire``, after the new drafts'
            review); the server computes it; ``None`` without the pre-fill reader.
        prefill_review: The questions the press's own drafting job wrote for the latest read,
            which the Brief marks and asks Bruno to review before the fill; ``None`` otherwise.
        prefill_drafting_failed: That job ended without a draft for every asked question: the
            Brief says so; the next press reuses the read and drafts again.
        sent_question: ``Tu l'as envoyée ?`` about the latest pre-fill (story 9.6): while its
            handed-over window is open the Brief waits; once closed, it asks. ``None`` when
            there is nothing to ask, or without its reader.
    """

    display_no: int
    title: str
    company: str
    location: str | None = None
    hydration: Hydration
    apply_url: str | None = None
    score: BriefScore | None = None
    cv: BriefCv | None = None
    rejection: BriefRejection | None = None
    answers: BriefAnswers | None = None
    field_list: AtsTarget
    form_readability: FormReadability
    job: BriefJob | None = None
    complete: bool = False
    application: BriefApplication | None = None
    prefill_readiness: PrefillReadiness | None = None
    latest_prefill: PrefillOutcome | None = None
    answers_stale: bool = False
    prefill_step: PrefillStep | None = None
    prefill_review: PrefillReview | None = None
    prefill_drafting_failed: bool = False
    sent_question: SentQuestion | None = None


def is_complete(
    job: BriefJob | None, *, adapted: bool, questions: bool, current_draft: bool
) -> bool:
    """Whether the package is whole and current.

    Args:
        job: The latest job, or ``None`` without one.
        adapted: A passed adaptation is stored under the current key.
        questions: The Offer has open questions.
        current_draft: A draft of its current open questions, in its language, is stored.

    Returns:
        Whether a current passed adaptation and, for open questions, a current draft exist;
        with a job, it must also have finished with the adaptation ``ok`` and its answers stage
        ``ok`` (a job from before the answers stage counts when no question is open).
    """
    artifacts = adapted and (current_draft or not questions)
    if job is None or not artifacts:
        return artifacts
    if job.status is not JobStatus.FINISHED or job.result != OK:
        return False
    answers = job.summary.answers_result
    return answers == OK or (answers is None and not questions)
