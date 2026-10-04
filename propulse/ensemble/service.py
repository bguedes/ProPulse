"""The Ensemble's service: find an Offer by number or id, then run the Ensemble or read its run.

It backs ``POST /api/offers/{ref}/ensemble`` and ``offer ensemble N`` (stories 4.1 to 4.3), and
``GET /api/offers/{ref}/ensemble/latest`` (story 4.3), and generation's adapt step when
``PROPULSE_ENSEMBLE`` is on (story 4.3b). A run is stored once it ends, and what
is answered is the stored run, read back as written; the latest run is read from the store,
never recomputed. One run per Offer at a time: a second request while one runs is refused,
never queued, so a retried request cannot start more calls on the same Offer.

Story 4.6 adds the re-run and its estimate. :meth:`EnsembleService.estimate` projects one run's
cost from the calls it would make (``Ensemble.planned_calls``) with the cost projector, against
the month's spend and the cap; no model is called. :meth:`EnsembleService.rerun` runs the
Ensemble alone again on the same inputs, a fresh run stored append-only (the hydration, the
field list and the baseline adaptation are never recomputed), under the same one-run-per-Offer
guard. Before running it projects the run and audits ``ensemble.rerun_requested`` (the Offer's
number, the projected cost, actor ``bruno``; status ``requested``, ``cost_cap``,
``unestimated`` or ``unestimable``). It refuses with :class:`CostCapExceeded` when a hosted
projection would take the month over its cap, nothing run; a projection of 0 never does, as a
local call is never blocked. A projection that cannot be made (no projection wired, no pricing,
an unreadable ledger) refuses the re-run when the plan reaches a hosted model: the cap fails
closed; a plan wholly on local models runs unchecked. With generation's Ensemble on, the new
run's winner is then adopted through the 4.3b path; a failure there is audited
``ensemble.fallback`` (``not_recorded``) and the stored run is still answered. An override of an
earlier run stays recorded against that run.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.ensemble_estimate import EnsembleEstimate, PlannedCall
from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.offers import Offer
from propulse.ports.cost import CostProjector
from propulse.ports.errors import CostCapExceeded, EnsembleBusy, EstimateUnavailable

RERUN_REQUESTED_EVENT: Final = "ensemble.rerun_requested"
FALLBACK_EVENT: Final = "ensemble.fallback"
REQUESTED: Final = "requested"
COST_CAP: Final = "cost_cap"
UNESTIMATED: Final = "unestimated"
UNESTIMABLE: Final = "unestimable"
NO_PROJECTION: Final = "no cost projection is wired, so a run's cost cannot be estimated"

type Find = Callable[[UUID | int], Offer]
type RunEnsemble = Callable[[Offer], EnsembleRecord]
type LatestRun = Callable[[UUID], EnsembleRecord | None]
type Plan = Callable[[Offer], tuple[PlannedCall, ...]]
type Adopt = Callable[[Offer, EnsembleRecord], object]


class EnsembleService:
    """Runs the Ensemble on one Offer, one run per Offer, and reads its latest stored run."""

    def __init__(
        self,
        find: Find,
        run: RunEnsemble,
        latest: LatestRun,
        *,
        plan: Plan | None = None,
        projector: CostProjector | None = None,
        adopt: Adopt | None = None,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            run: The Ensemble's ``record(offer)``: runs it and answers the stored run.
            latest: The Offer's latest stored run, or ``None``.
            plan: The Ensemble's ``planned_calls(offer)``: the calls a run would make.
            projector: Projects those calls' cost and reads the month's spend and the cap;
                without it (or ``plan``) nothing is estimated and a forced re-run is refused.
            adopt: Adopts a re-run's winner (generation's Ensemble on, story 4.3b); what it
                raises is audited, never answered. ``None`` when generation's Ensemble is off.
        """
        self._find = find
        self._run = run
        self._latest = latest
        self._plan = plan
        self._projector = projector
        self._adopt = adopt
        self._guard = threading.Lock()
        self._running: set[UUID] = set()

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        """Run the Ensemble on the Offer ``ref``, unless a run of it is in progress.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            EnsembleBusy: The Ensemble is already running on this Offer; nothing was started.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read, or the run could not be stored.
        """
        offer = self._find(ref)
        with self._claimed(offer):
            return offer, self._run(offer)

    def rerun(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        """Re-run the Ensemble alone on the Offer ``ref``, after a pre-run cap check.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            EnsembleBusy: The Ensemble is already running on this Offer; nothing was started.
            CostCapExceeded: The run's projection would exceed the cap; nothing was run.
            EstimateUnavailable: The plan cannot be projected (no projection wired, or no
                pricing for a hosted row); nothing was run.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store or the ledger could not be read (a hosted plan), or the run
                could not be stored.
            PricingError: A hosted row has no rates; nothing was run.
        """
        offer = self._find(ref)
        with self._claimed(offer):
            estimate = self._checked(offer)
            if estimate is not None and estimate.breaches_cap:
                raise CostCapExceeded(
                    month_to_date=estimate.spent_micro_eur,
                    projection=estimate.projected_micro_eur,
                    cap=estimate.cap_micro_eur,
                )
            record = self._run(offer)
            self._adopted(offer, record)
            return offer, record

    def estimate(self, ref: UUID | int) -> tuple[Offer, EnsembleEstimate]:
        """The Offer ``ref`` and one run's projected cost against the month; no model call.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store or the ledger could not be read.
            PricingError: A hosted row has no rates.
            EstimateUnavailable: No cost projection is wired, or no pricing is loaded.
        """
        offer = self._find(ref)
        if self._plan is None or self._projector is None:
            raise EstimateUnavailable(NO_PROJECTION)
        return offer, _estimate_of(self._projector, self._plan(offer))

    def latest(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord | None]:
        """The Offer ``ref`` and its latest stored run, or ``None`` before its first.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        return offer, self._latest(offer.id)

    def _checked(self, offer: Offer) -> EnsembleEstimate | None:
        """The run's estimate, audited; ``None`` for a local plan that cannot be estimated.

        Raises:
            EstimateUnavailable: No projection is wired; audited ``unestimable``.
            Exception: The projection failed for a plan reaching a hosted model; audited
                ``unestimable``, then raised unchanged.
        """
        if self._plan is None or self._projector is None:
            _audit_request(offer, None, UNESTIMABLE)
            raise EstimateUnavailable(NO_PROJECTION)
        plan = self._plan(offer)  # a missing precondition is raised as it is
        local = self._projector.all_local(plan)
        try:
            estimate = _estimate_of(self._projector, plan)
        except Exception:
            if local:  # a local call is never blocked: the run goes on unchecked
                _audit_request(offer, None, UNESTIMATED)
                return None
            _audit_request(offer, None, UNESTIMABLE)
            raise
        _audit_request(offer, estimate, COST_CAP if estimate.breaches_cap else REQUESTED)
        return estimate

    def _adopted(self, offer: Offer, record: EnsembleRecord) -> None:
        """Hand the stored run to the adoption path; a failure there never fails the re-run."""
        if self._adopt is None:
            return
        try:
            self._adopt(offer, record)
        except Exception as err:  # the run is stored: it is answered, the failure audited
            observability.emit(
                FALLBACK_EVENT,
                component=Component.ENSEMBLE,
                level="error",
                offer_id=offer.id,
                status="not_recorded",
                payload={"run_id": str(record.id), **observability.describe_error(err)},
            )

    @contextmanager
    def _claimed(self, offer: Offer) -> Iterator[None]:
        """Hold the Offer's one run slot for the block; refused when a run already holds it.

        Raises:
            EnsembleBusy: The Ensemble is already running on this Offer.
        """
        with self._guard:
            if offer.id in self._running:
                raise EnsembleBusy(offer.display_no)
            self._running.add(offer.id)
        try:
            yield
        finally:
            with self._guard:
                self._running.discard(offer.id)


def _estimate_of(projector: CostProjector, plan: tuple[PlannedCall, ...]) -> EnsembleEstimate:
    return EnsembleEstimate(
        projected_micro_eur=projector.projected_cost(plan),
        spent_micro_eur=projector.month_to_date(),
        cap_micro_eur=projector.cap_micro_eur,
        local=projector.all_local(plan),
    )


def _audit_request(offer: Offer, estimate: EnsembleEstimate | None, status: str) -> None:
    """``ensemble.rerun_requested``: the Offer, the projected cost, actor ``bruno``."""
    observability.emit(
        RERUN_REQUESTED_EVENT,
        component=Component.ENSEMBLE,
        actor="bruno",
        offer_id=offer.id,
        status=status,
        cost_micro_eur=None if estimate is None else estimate.projected_micro_eur,
        payload={"display_no": offer.display_no},
    )
