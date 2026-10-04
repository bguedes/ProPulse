"""Bruno overrules the Judge (story 4.5): his choice becomes the Offer's adapted CV.

:class:`EnsembleOverrides` backs ``POST /api/offers/{ref}/ensemble/override``. Bruno names the
run he was shown and a candidate of it:

1. The run must be the Offer's latest stored run (else :class:`OverrideStale`), and the
   candidate one it kept (else :class:`NotSelectable`): never a discarded or dropped one.
2. The run must still describe the Offer's current adaptation inputs: when the CV, the Offer or
   its Score changed since, the choice is refused with :class:`OverrideInputsChanged`, whose
   remedy is a new run. A prompt edit of the baseline adaptation changes its cache key, not the
   run's inputs, so the choice is adopted under the new key.
3. The Offer's Application must not be marked submitted yet (else
   :class:`ApplicationSubmitted`): what was sent cannot change. Before that, a choice is
   allowed, and a later freeze snapshots it.
4. The override (the Application, the run, the Judge's winner, ``None`` without one, the chosen
   adapter and the adopting adaptation's run key) and the adaptation adopting it are appended in
   one ``BEGIN IMMEDIATE`` unit of work. Steps 1 to 3 are checked again inside it, before the
   writes, so a run stored or an input changed meanwhile refuses the choice. The adaptation goes
   through the 4.3b adoption path (:func:`adoption_of`) under AdaptStage's current cache key, so
   the package, the Brief, the answers, Copy Package and the freeze read it unchanged. It is
   marked ``ensemble_overridden`` when the choice differs from a Judge's winner, and
   ``ensemble_unjudged`` when the run had none; either keeps it current as a cache hit whatever
   ``PROPULSE_ENSEMBLE`` says (AD-23). Choosing the Judge's winner again records an override back
   to it, marked neither.
5. A zero-cost ledger row links the adaptation to the chosen candidate's own call, so the
   Brief's marker names the model that wrote it; a row that cannot be written only leaves the
   marker out.
6. ``judge.overridden`` (component ``judge``, actor ``bruno``) names the Offer, the run, the
   Judge's winner and the chosen adapter; never a word of a CV.

The stored Judge decision is never changed, and nothing is re-run. A run's choice is live
(:meth:`EnsembleOverrides.live`) only while the adaptation its latest override adopted is the
current one under AdaptStage's cache key: after a forced regeneration or a cache invalidation,
the override stays recorded, but the run reports no choice, as the Brief shows another CV.
"""

import threading
from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import AdaptInputs, run_key
from propulse.domain.applications import ApplicationStatus
from propulse.domain.components import Component
from propulse.domain.ensemble import EnsembleAdapter, ensemble_run_key, ensemble_run_key_of
from propulse.domain.ensemble_override import (
    EnsembleOverride,
    NewEnsembleOverride,
    override_run_key,
    selectable,
)
from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.pipeline.ensemble_adoption import adoption_of, link_marker
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.applications import ApplicationRepository
from propulse.ports.cost import CostLedger
from propulse.ports.ensemble import EnsembleOverrideRepository
from propulse.ports.errors import (
    ApplicationSubmitted,
    NoCvImported,
    NotSelectable,
    OfferNotHydrated,
    OfferNotScored,
    OverrideInputsChanged,
    OverrideStale,
    StoreError,
)

OVERRIDDEN_EVENT: Final = "judge.overridden"
NO_APPLICATION: Final = "the Offer has no Application to record the choice against"
NOT_ADOPTABLE: Final = "the chosen candidate could not be adopted"
OPEN_STATUSES: Final = frozenset({ApplicationStatus.IDENTIFIED, ApplicationStatus.PACKAGE_READY})
"""The Application statuses a choice is still allowed in: before it is marked submitted."""
PRECONDITIONS: Final = (OfferNotHydrated, OfferNotScored, NoCvImported)

type Find = Callable[[UUID | int], Offer]
type LatestRun = Callable[[UUID], EnsembleRecord | None]
type InputsOf = Callable[[Offer], AdaptInputs]


class EnsembleOverrides:
    """Records Bruno's choice among the latest run's kept candidates and adopts it."""

    def __init__(
        self,
        find: Find,
        latest_run: LatestRun,
        overrides: EnsembleOverrideRepository,
        applications: ApplicationRepository,
        adaptations: AdaptationRepository,
        ledger: CostLedger,
        *,
        inputs_of: InputsOf,
        adapt_config: str,
        prompt_versions: Callable[[], dict[EnsembleAdapter, str]],
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            latest_run: The Offer's latest stored Ensemble run, or ``None``.
            overrides: The append-only overrides, written with their adoptions.
            applications: The Applications, for the Offer's.
            adaptations: The adaptations, for the current one under the cache key.
            ledger: The cost ledger, for the row linking the adaptation to its own call.
            inputs_of: ``AdaptStage.inputs_of``: the Offer's adaptation inputs, which the run's
                key and the baseline's cache key are derived from.
            adapt_config: The adaptation stage's configuration version, for its cache key.
            prompt_versions: Each adapter's prompt hash, the chosen one's stored as its prompt
                version.
        """
        self._find = find
        self._latest_run = latest_run
        self._overrides = overrides
        self._applications = applications
        self._adaptations = adaptations
        self._ledger = ledger
        self._inputs_of = inputs_of
        self._adapt_config = adapt_config
        self._prompt_versions = prompt_versions
        self._lock = threading.Lock()

    def live(self, offer: Offer, record: EnsembleRecord) -> EnsembleAdapter | None:
        """The adapter Bruno chose in ``record``, while its adoption is the current adaptation.

        Returns:
            The latest override's adapter when the adaptation it adopted is the latest under
            AdaptStage's current cache key; ``None`` otherwise, or when the Offer's adaptation
            preconditions no longer hold.

        Raises:
            StoreError: The overrides or the adaptations could not be read.
        """
        latest = self._overrides.latest_for_run(record.id)
        if latest is None:
            return None
        try:
            inputs = self._inputs_of(offer)
        except PRECONDITIONS:  # nothing can be current without them
            return None
        current = self._adaptations.latest_cached(self._cache_key(offer, inputs))
        adopted = current is not None and current.run_key == latest.adaptation_run_key
        return latest.to_adapter if adopted else None

    def choose(
        self, ref: UUID | int, run_id: UUID, adapter: EnsembleAdapter
    ) -> tuple[Offer, EnsembleRecord, EnsembleOverride]:
        """Record that Bruno chose ``adapter`` in the run ``run_id`` of the Offer ``ref``.

        Returns:
            The Offer, the run as stored (its Judge decision unchanged) and the override.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OverrideStale: The run is not the Offer's latest; nothing was stored.
            NotSelectable: ``adapter`` is not a kept candidate of the run; nothing was stored.
            OverrideInputsChanged: The run's inputs changed since; nothing was stored.
            ApplicationSubmitted: The Application is marked submitted; nothing was stored.
            OfferNotHydrated: The Offer's full text is missing; nothing was stored.
            OfferNotScored: It has no Score; nothing was stored.
            NoCvImported: No CV is imported; nothing was stored.
            StoreError: The store could not be read or written; nothing was stored.
        """
        offer = self._find(ref)
        with self._lock:
            record = self._check_run(offer, run_id)
            if adapter not in selectable(record):
                raise NotSelectable(adapter.value)
            inputs = self._check_inputs(offer, record)
            application_id = self._check_application(offer)
            stored = self._store(offer, record, adapter, inputs, application_id)
        self._audit(offer, record, stored)
        return offer, record, stored

    def _check_run(self, offer: Offer, run_id: UUID) -> EnsembleRecord:
        record = self._latest_run(offer.id)
        if record is None or record.id != run_id:
            raise OverrideStale(offer.display_no)
        return record

    def _check_inputs(self, offer: Offer, record: EnsembleRecord) -> AdaptInputs:
        inputs = self._inputs_of(offer)
        digest = inputs.input_hash()
        if record.run_key != ensemble_run_key_of(offer.id, digest, record.config_version):
            raise OverrideInputsChanged(offer.display_no)
        return inputs

    def _check_application(self, offer: Offer) -> UUID:
        application = self._applications.for_offer(offer.id)
        if application is None:  # a hydrated Offer always has one
            raise StoreError(NO_APPLICATION)
        if application.status not in OPEN_STATUSES:
            raise ApplicationSubmitted(offer.display_no)
        return application.id

    def _cache_key(self, offer: Offer, inputs: AdaptInputs) -> str:
        return run_key(offer.id, inputs.input_hash(), self._adapt_config)

    def _store(
        self,
        offer: Offer,
        record: EnsembleRecord,
        adapter: EnsembleAdapter,
        inputs: AdaptInputs,
        application_id: UUID,
    ) -> EnsembleOverride:
        """Append the override and its adoption, checked again under the write lock."""
        override = NewEnsembleOverride(
            application_id=application_id,
            offer_id=offer.id,
            ensemble_run_id=record.id,
            from_adapter=record.winner,
            to_adapter=adapter,
            adaptation_run_key=override_run_key(record.run_key, record.id, uuid7()),
        )
        adoption = adoption_of(
            record,
            adapter,
            run_key=override.adaptation_run_key,
            cache_key=self._cache_key(offer, inputs),
            target_language=inputs.target_language,
            cv_version=inputs.cv_version,
            prompt=self._prompt_versions().get(adapter),
            overridden=override.overrules,
            unjudged=override.unjudged,
        )
        if adoption is None:  # every kept candidate has a CV and a prompt version
            raise StoreError(NOT_ADOPTABLE)

        def verify() -> None:
            self._check_run(offer, record.id)
            if self._check_inputs(offer, record).input_hash() != inputs.input_hash():
                raise OverrideInputsChanged(offer.display_no)
            self._check_application(offer)

        stored, adopted = self._overrides.add(override, adoption, verify=verify)
        own = ensemble_run_key(adapter, offer.id, inputs.input_hash(), record.config_version)
        link_marker(self._ledger, offer, adopted, adapter, own)
        return stored

    @staticmethod
    def _audit(offer: Offer, record: EnsembleRecord, stored: EnsembleOverride) -> None:
        origin = stored.from_adapter
        restored = origin is not None and not stored.overrules
        observability.emit(
            OVERRIDDEN_EVENT,
            component=Component.JUDGE,
            actor="bruno",
            offer_id=offer.id,
            run_key=record.run_key,
            status="judge_restored" if restored else "overridden",
            payload={
                "run_id": str(record.id),
                "from": None if origin is None else origin.value,
                "to": stored.to_adapter.value,
            },
        )
