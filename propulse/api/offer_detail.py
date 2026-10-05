"""The Offer detail's payload (``GET /api/offers/{ref}``), split out of :mod:`propulse.api.offers`.

The detail is the Offer's DTO filled with what only the detail carries: its resolved field list
and its values, its latest generation job, its merged answers, its found posting, its pre-fill
readiness and latest outcome (story 6.5), its generation readiness (story 9.1) and the clear
match that confirmed itself (story 9.3). Each part is
filled only when its source is wired; a source whose store cannot be read leaves its part
``null`` and is recorded by type.
"""

from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from propulse.api.common import report_failure
from propulse.api.offer_readiness import ReadinessSources, with_readiness
from propulse.api.offer_services import (
    AnswerViews,
    FieldListResolver,
    FieldValues,
    LatestJobs,
    PostingMatchService,
    PrefillStateReader,
)
from propulse.domain.answers import AnswerView
from propulse.domain.jobs import OfferJob
from propulse.domain.offers import FETCHED, Offer, OfferDTO, PostingMatch
from propulse.pipeline.field_lists import ResolvedList
from propulse.ports.errors import StoreError

LATEST_JOB_FAILED: Final = "latest_job_failed"
ANSWERS_FAILED: Final = "answers_failed"


@dataclass(frozen=True)
class DetailSources:
    """The detail's optional sources; each absent one leaves its part as the DTO has it.

    Attributes:
        values: Fills the field list's values from the confirmed CV.
        jobs: The Offer's latest generation job.
        answers: Its merged answers.
        matches: Its found posting.
        lists: Resolves its field list, observed or anticipated.
        prefills: Its pre-fill readiness and latest outcome; needs ``lists``.
        readiness: What its generation readiness reads; ``None`` leaves it ``null``.
    """

    values: FieldValues | None = None
    jobs: LatestJobs | None = None
    answers: AnswerViews | None = None
    matches: PostingMatchService | None = None
    lists: FieldListResolver | None = None
    prefills: PrefillStateReader | None = None
    readiness: ReadinessSources | None = None


def _latest_job(jobs: LatestJobs, offer_id: UUID) -> OfferJob | None:
    """The Offer's latest job; ``None`` when the jobs store cannot be read, recorded by type."""
    try:
        return jobs.latest_for_offer(offer_id)
    except StoreError as err:
        report_failure(LATEST_JOB_FAILED, err)
        return None


def _answers(
    answers: AnswerViews, offer: Offer, resolved: ResolvedList | None
) -> tuple[AnswerView, ...] | None:
    """The Offer's merged answers; ``None`` when they cannot be read, recorded by type."""
    try:
        return answers.views(offer, resolved)
    except Exception as err:  # the detail must still answer; nothing leaks but the type
        report_failure(ANSWERS_FAILED, err)
        return None


def with_match(dto: OfferDTO, match: PostingMatch | None) -> OfferDTO:
    """``dto`` answered ``fetched`` with its found posting, when it has one; else as it is."""
    if match is None:
        return dto
    return dto.model_copy(update={"hydration": FETCHED, "posting_match": match})


def detail_json(dto: OfferDTO, offer: Offer, sources: DetailSources) -> dict[str, Any]:
    """The detail read's payload: ``dto`` filled from ``sources``.

    Its field list is the one ``lists`` resolves, when given (else the DTO's anticipated one),
    its values come from ``values``, its latest generation job from ``jobs``, its merged answers
    from ``answers`` and its found posting from ``matches``, each when given; without one, or
    when its store cannot be read, ``job`` or ``answers`` is ``null``. Its pre-fill readiness
    and latest outcome come from ``prefills`` (story 6.5), when it and ``lists`` are given;
    without the resolver, readiness is not reported. Its generation readiness (story 9.1) is
    derived when ``readiness`` is given, else ``null``.
    """
    if sources.matches is not None:
        dto = with_match(dto, sources.matches.proposal(offer))
        auto = sources.matches.auto_match(offer)
        dto = dto.model_copy(update={"auto_confirmed": auto is not None, "auto_match": auto})
    resolved = None if sources.lists is None else sources.lists.resolve(offer)  # once
    if resolved is not None:
        dto = dto.model_copy(update={"field_list": resolved.target})
    if sources.values is not None:
        dto = dto.model_copy(update={"field_list": sources.values.fill(offer.id, dto.field_list)})
    if sources.jobs is not None:
        dto = dto.model_copy(update={"job": _latest_job(sources.jobs, offer.id)})
    if sources.answers is not None:
        dto = dto.model_copy(update={"answers": _answers(sources.answers, offer, resolved)})
    if sources.prefills is not None and resolved is not None:  # never "not read" from a guess
        state = sources.prefills.state(offer, resolved.target)
        dto = dto.model_copy(
            update={"prefill_readiness": state.readiness, "latest_prefill": state.latest}
        )
    if sources.readiness is not None:
        dto = with_readiness(dto, offer, sources.readiness)
    return dto.to_json()
