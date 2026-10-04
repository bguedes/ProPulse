"""The Ensemble runs port: every run appended once, read back for display (story 4.3).

``ensemble_runs`` and ``ensemble_candidates`` are append-only: a run and its candidate rows are
written in one unit of work, after the run, and never updated or deleted. What is displayed is
read back from them, never recomputed.

``ensemble_fallbacks`` (story 4.3b) is append-only too: one row each time generation kept the
baseline adaptation because the Ensemble gave no CV, against that adaptation's run key, so the
Application Brief can say why.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.ensemble_adoption import EnsembleFallback, NewEnsembleFallback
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
