"""The Ensemble runs port: every run appended once, read back for display (story 4.3).

``ensemble_runs`` and ``ensemble_candidates`` are append-only: a run and its candidate rows are
written in one unit of work, after the run, and never updated or deleted. What is displayed is
read back from them, never recomputed.

``ensemble_fallbacks`` (story 4.3b) is append-only too: one row each time generation kept the
baseline adaptation because the Ensemble gave no CV, against that adaptation's run key, so the
Application Brief can say why.

``ensemble_overrides`` (story 4.5) is append-only: one row each time Bruno chose a kept
candidate of a run, against the Application, appended with the adaptation adopting it in one
unit of work.
"""

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.ensemble_adoption import EnsembleFallback, NewEnsembleFallback
from propulse.domain.ensemble_override import EnsembleOverride, NewEnsembleOverride
from propulse.domain.ensemble_record import EnsembleRecord, NewEnsembleRecord


class EnsembleRunRepository(Protocol):
    """Appends Ensemble runs with their candidates and reads them back."""

    def add(self, record: NewEnsembleRecord) -> EnsembleRecord:
        """Append ``record`` and its candidate rows in one unit of work, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        ...

    def latest_for_offer(self, offer_id: UUID) -> EnsembleRecord | None:
        """The Offer's last stored run with its candidates, or ``None`` before its first.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, a row that cannot be read back included.
        """
        ...


class EnsembleFallbackRepository(Protocol):
    """Appends the baseline adaptations kept because the Ensemble gave no CV, and reads them."""

    def add(self, fallback: NewEnsembleFallback) -> EnsembleFallback:
        """Append ``fallback``, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        ...

    def latest_for(self, adaptation_run_key: str) -> EnsembleFallback | None:
        """The last fallback recorded against the adaptation ``adaptation_run_key``, or ``None``.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, a row that cannot be read back included.
        """
        ...


class EnsembleOverrideRepository(Protocol):
    """Appends Bruno's choices among a run's kept candidates, and reads a run's live one."""

    def add(
        self,
        override: NewEnsembleOverride,
        adoption: NewAdaptation,
        *,
        verify: Callable[[], None],
    ) -> tuple[EnsembleOverride, Adaptation]:
        """Append ``override`` and the adaptation adopting it in one unit of work, dated now.

        ``verify`` runs inside that unit of work, after its ``BEGIN IMMEDIATE``, before anything
        is written: no other writer can change what it checks until the unit commits. Whatever
        it raises propagates, nothing written.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, an adoption that does not match the override or a
                run key already stored included; nothing was written.
        """
        ...

    def latest_for_run(self, run_id: UUID) -> EnsembleOverride | None:
        """The last override recorded against the run ``run_id``, or ``None``.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, a row that cannot be read back included.
        """
        ...
