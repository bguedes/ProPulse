"""The careers health port: what each read says about an employer's source (story 8.5).

``careers_health`` is append-only: one row per index or detail read that says something about
its source. An employer's source is degraded while its latest row is ``degraded``; a later
``ok`` row clears it. Nothing is ever updated or deleted.
"""

from typing import Protocol

from propulse.domain.careers import (
    DegradedSource,
    HealthChange,
    HealthObservation,
    HealthSource,
    HealthStatus,
)


class CareersHealthRepository(Protocol):
    """Appends health observations and answers which sources are degraded now."""

    def add(self, observation: HealthObservation) -> HealthChange:
        """Append ``observation``.

        Returns:
            Whether it opens a degraded streak (``degraded``, and the latest row before it for
            the same employer and source is not, or there is none), or closes one (``ok`` after
            a ``degraded`` row: when that streak began).

        Raises:
            StoreError: The store could not be written; nothing was written.
        """
        ...

    def latest_status(self, employer: str, source: HealthSource) -> HealthStatus | None:
        """The status of the employer source's latest row; ``None`` without one.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def degraded_now(self) -> list[DegradedSource]:
        """Every employer source whose latest row is ``degraded``, by employer then source.

        Each carries its latest cause and ``since``, the first row of its current streak.

        Raises:
            StoreError: The store could not be read.
        """
        ...
