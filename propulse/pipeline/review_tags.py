"""The morning list's tag of an Offer an automatic job generated (story 9.4), read on the server.

:class:`ReviewTags` reads each listed Offer's latest job in one query, and only for a hydrated
Offer whose latest job is automatic (and not joined by Bruno) reads its Application, its latest
frozen package and its outcome under the current key (``OfferPackage.review_state``).
:func:`~propulse.domain.auto_generation.review_tag` decides: ``prête à relire`` (with ``à
vérifier`` or ``réponses non vérifiées``), ``génération sans version retenue`` or ``génération
échouée``. Every tag clears once Bruno copies or pre-fills (each freezes a package), marks the
Application submitted, or the text changes; a ready tag also once the drafts go stale.

It reads only: nothing is written, and nothing raises. An Offer whose facts cannot be read gets
no tag; the failure is recorded once per Offer, job and error type, not on every poll.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.applications import Application
from propulse.domain.auto_generation import AdaptationState, AutoReview, review_tag
from propulse.domain.components import Component
from propulse.domain.jobs import Job
from propulse.domain.offers import Offer
from propulse.domain.packages import PackageSnapshot
from propulse.domain.prefill import is_submitted
from propulse.domain.scorable import text_hash
from propulse.ports.jobs import JobRepository

UNREAD_EVENT: Final = "job.review_tag_unread"
HYDRATED: Final = frozenset({"driven", "pasted"})
MAX_WARNED: Final = 1000
"""How many failures are remembered before the memory is forgotten, so it stays bounded."""

type ApplicationOf = Callable[[UUID], Application | None]
type LatestPackage = Callable[[UUID], PackageSnapshot | None]
type ReviewState = Callable[[Offer], AdaptationState]


class ReviewTags:
    """Derives the morning list's tags; never writes, never raises."""

    def __init__(
        self,
        jobs: JobRepository,
        application: ApplicationOf,
        latest_package: LatestPackage,
        review_state: ReviewState,
    ) -> None:
        """Wire the reader.

        Args:
            jobs: The generation jobs, for each Offer's latest one.
            application: The Offer's Application, or ``None``.
            latest_package: The Offer's latest frozen package, or ``None``.
            review_state: ``OfferPackage.review_state``: the outcome under the current key.
        """
        self._jobs = jobs
        self._application = application
        self._latest_package = latest_package
        self._review_state = review_state
        self._warned: set[tuple[UUID | None, UUID | None, str]] = set()
        self._lock = threading.Lock()

    def tags(self, offers: Sequence[Offer]) -> Mapping[UUID, AutoReview]:
        """Each tagged Offer's tag, by id; an Offer without a tag is absent."""
        try:
            latest = self._jobs.latest_for_offers(offer.id for offer in offers)
        except Exception as err:  # the list must render: no tag
            self._unread(None, None, err)
            return {}
        found: dict[UUID, AutoReview] = {}
        for offer in offers:
            job = latest.get(offer.id)
            if job is None or not job.automatic or offer.hydration not in HYDRATED:
                continue  # an Offer taken back to its snippet (9.3's revert) shows no tag
            try:
                tag = self._tag(offer, job)
            except Exception as err:  # this Offer gets no tag
                self._unread(offer.id, job.id, err)
                continue
            if tag is not None:
                found[offer.id] = tag
        return found

    def _tag(self, offer: Offer, job: Job) -> AutoReview | None:
        if job.in_flight:
            return None
        current = job.text_hash is None or job.text_hash == text_hash(offer)
        application = self._application(offer.id)
        submitted = application is not None and is_submitted(application.status)
        package = self._latest_package(offer.id)
        frozen = package is not None and package.created_at >= job.created_at
        if submitted or frozen or not current:
            return None
        return review_tag(
            job,
            frozen_since=False,
            submitted=False,
            text_current=True,
            state=self._review_state(offer),
        )

    def _unread(self, offer_id: UUID | None, job_id: UUID | None, error: BaseException) -> None:
        """Record a failure once per Offer, job and error type."""
        key = (offer_id, job_id, type(error).__name__)
        with self._lock:
            if key in self._warned:
                return
            self._warned = (set() if len(self._warned) >= MAX_WARNED else self._warned) | {key}
        observability.emit(
            UNREAD_EVENT,
            component=Component.GENERATOR,
            level="warning",
            offer_id=offer_id,
            status="unread",
            payload=observability.describe_error(error),
        )
