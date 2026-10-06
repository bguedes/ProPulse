"""The generation worker's queue (story 9.4): Bruno's jobs first, then the automatic ones.

Each job id waits once, at its best priority: a job Bruno starts or joins (priority 0) runs
before every queued automatic job (priority 1), so his job never waits behind more than the
automatic job already running. Within one priority, jobs run in the order they were queued. A
job queued again at a better priority moves up; the entry it leaves behind is skipped.
"""

import itertools
import queue
import threading
from typing import Final
from uuid import UUID

BRUNO_FIRST: Final = 0
AUTOMATIC: Final = 1


class JobQueue:
    """Job ids by priority, each waiting at most once; thread-safe."""

    def __init__(self) -> None:
        """An empty queue."""
        self._heap: queue.PriorityQueue[tuple[int, int, UUID]] = queue.PriorityQueue()
        self._waiting: dict[UUID, int] = {}
        self._lock = threading.Lock()
        self._order = itertools.count()

    def put(self, job_id: UUID, *, automatic: bool = False) -> bool:
        """Queue ``job_id``, or move it up when it waits at a lower priority.

        Returns:
            Whether it was queued or moved up; ``False`` when it already waits as high.
        """
        priority = AUTOMATIC if automatic else BRUNO_FIRST
        with self._lock:
            waiting = self._waiting.get(job_id)
            if waiting is not None and waiting <= priority:
                return False
            self._waiting = {**self._waiting, job_id: priority}
            self._heap.put((priority, next(self._order), job_id))
        return True

    def get(self, timeout: float | None = None) -> UUID:
        """The next job id, waiting up to ``timeout`` seconds (``None``: not at all).

        Raises:
            queue.Empty: Nothing is queued, after the wait.
        """
        while True:
            if timeout is None:
                priority, _, job_id = self._heap.get_nowait()
            else:
                priority, _, job_id = self._heap.get(timeout=timeout)
            with self._lock:
                if self._waiting.get(job_id) != priority:  # moved up: this entry is left behind
                    continue
                self._waiting = {k: v for k, v in self._waiting.items() if k != job_id}
            return job_id

    def clear(self) -> None:
        """Forget every queued job id."""
        with self._lock:
            self._waiting = {}
            while True:
                try:
                    self._heap.get_nowait()
                except queue.Empty:
                    return

    def __len__(self) -> int:
        """How many job ids wait."""
        with self._lock:
            return len(self._waiting)
