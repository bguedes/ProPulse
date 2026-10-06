"""The windows a fill handed over, in memory only (story 9.6, AD-29 as amended on 2026-10-05).

:class:`Handovers` remembers, for each fill that carried an opaque ``fill_ref`` and handed its
window to Bruno, the reference, the form's host, whether the window is still open and, once it
closed, when. The driver records a hand-over when it starts holding the window and its closing
when the hold ends, whether Bruno closed it, the browser went away or the companion's stop closed
it. The companion's existing ``status`` operation reads :meth:`Handovers.report`, which carries
the protocol version and, per window, the reference and the state only; the host and the closing
time never leave this object. There is no other reader and no operation of its own.

Nothing is written anywhere: the list lives in this object, bounded at
:data:`~propulse.domain.driver.MAX_HANDED_OVER` entries, oldest dropped first, and is gone when
the companion stops. A closing is reported, never acted on.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from propulse.domain.driver import (
    MAX_HANDED_OVER,
    PROTOCOL_VERSION,
    CompanionStatus,
    HandedOverWindow,
    WindowState,
)

type WallClock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Handover:
    """One remembered window: what is reported, and what stays here."""

    fill_ref: str
    host: str
    state: WindowState
    closed_at: datetime | None = None


class Handovers:
    """The handed-over windows, newest last; thread-safe, in memory only."""

    def __init__(self, clock: WallClock = _utc_now, limit: int = MAX_HANDED_OVER) -> None:
        """Start with no window.

        Args:
            clock: The current UTC time, for each window's closing time.
            limit: How many windows are remembered, 1 to ``MAX_HANDED_OVER``; the oldest is
                dropped first.

        Raises:
            ValueError: ``limit`` is outside 1 to ``MAX_HANDED_OVER``.
        """
        if not 1 <= limit <= MAX_HANDED_OVER:
            raise ValueError(f"limit must be 1 to {MAX_HANDED_OVER}")
        self._clock = clock
        self._limit = limit
        self._lock = threading.Lock()
        self._windows: tuple[Handover, ...] = ()

    def handed_over(self, fill_ref: str | None, host: str) -> None:
        """Record that the window of the fill ``fill_ref`` on ``host`` is now Bruno's.

        A fill without a reference is not remembered: nothing could ask about it.
        """
        if fill_ref is None:
            return
        entry = Handover(fill_ref=fill_ref, host=host, state=WindowState.OPEN)
        with self._lock:
            kept = tuple(item for item in self._windows if item.fill_ref != fill_ref)
            self._windows = (*kept, entry)[-self._limit :]

    def closed(self, fill_ref: str | None) -> None:
        """Record that the window of the fill ``fill_ref`` closed, now; a no-op when unknown."""
        if fill_ref is None:
            return
        at = self._clock()
        with self._lock:
            self._windows = tuple(
                replace(item, state=WindowState.CLOSED, closed_at=at)
                if item.fill_ref == fill_ref and item.state is WindowState.OPEN
                else item
                for item in self._windows
            )

    def remembered(self) -> tuple[Handover, ...]:
        """Every remembered window, with its host and closing time; never sent anywhere."""
        with self._lock:
            return self._windows

    def report(self) -> CompanionStatus:
        """What ``status`` answers: running, the protocol version, each window's ref and state."""
        with self._lock:
            windows = tuple(
                HandedOverWindow(fill_ref=item.fill_ref, state=item.state) for item in self._windows
            )
        return CompanionStatus(protocol=PROTOCOL_VERSION, handed_over=windows)
