"""The live employer registry: the file merged with the entries accepted in the app (8.6a).

:class:`LiveRegistry` holds the registry loaded from ``config/employers.toml`` at boot and the
active accepted entries read from the store. The merge is cached until a declaration is written
(:meth:`LiveRegistry.invalidate`, called by every writer), so an acceptance takes effect without
a restart and a revocation at the next read: a careers run, a pasted URL's read, the resolution
sweep. A ``generic`` entry accepted from a pasted URL is read through the sitemaps its host's
``robots.txt`` listed, recorded since (story 8.6b). The file wins a collision: an accepted
entry sharing a name, an alias, its board or a host with a file entry is ``shadowed``, reported
once per entry and per process as ``employers.entry_shadowed``, and never fails anything.

:meth:`LiveRegistry.current` never raises: a store that cannot be read answers the file's
entries alone (narrower, never wider), emitted as ``employers.registry_read_failed`` by type
name, and is not cached. :meth:`LiveRegistry.strict` reads the store and raises: a decision is
never taken against the file alone.
"""

import threading
from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.employers import EmployerRegistry
from propulse.domain.registry_proposals import (
    MergedRegistry,
    active_entries,
    company_hash,
    merge_registry,
)
from propulse.domain.url_proposals import with_recorded_sitemaps
from propulse.ports.employer_registry import EmployerRegistryRepository

SHADOWED_EVENT: Final = "employers.entry_shadowed"
READ_FAILED_EVENT: Final = "employers.registry_read_failed"

type Secret = Callable[[], bytes]


class LiveRegistry:
    """The registry as it is now; thread-safe."""

    def __init__(
        self, file: EmployerRegistry, store: EmployerRegistryRepository, secret: Secret
    ) -> None:
        """Bind the file's registry and the store of accepted entries.

        Args:
            file: The registry loaded and validated from ``config/employers.toml`` at boot.
            store: The declarations, read when the cache is empty.
            secret: The install's secret, for the audit's keyed company hashes.
        """
        self._file = file
        self._store = store
        self._secret = secret
        self._lock = threading.Lock()
        self._cached: MergedRegistry | None = None
        self._reported: frozenset[UUID] = frozenset()

    @property
    def file(self) -> EmployerRegistry:
        """The file's entries alone."""
        return self._file

    def invalidate(self) -> None:
        """Forget the cached merge: a declaration was written."""
        with self._lock:
            self._cached = None

    def strict(self) -> MergedRegistry:
        """The merge, read from the store now and cached.

        Raises:
            StoreError: The store could not be read; nothing is cached.
        """
        declarations, recorded = self._store.registry_state()  # one consistent read
        merged = merge_registry(
            self._file, with_recorded_sitemaps(active_entries(declarations), recorded)
        )
        with self._lock:
            self._cached = merged
        self._report(merged)
        return merged

    def merged(self) -> MergedRegistry:
        """The cached merge, or a fresh one; never raises (the file alone on a store failure)."""
        with self._lock:
            cached = self._cached
        if cached is not None:
            return cached
        try:
            return self.strict()
        except Exception as err:  # narrower, never wider: the file alone is still declared
            observability.emit(
                READ_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )
            return MergedRegistry(self._file)

    def current(self) -> EmployerRegistry:
        """The registry a run reads now: :meth:`merged`'s registry."""
        return self.merged().registry

    def _report(self, merged: MergedRegistry) -> None:
        with self._lock:
            fresh = [d for d in merged.shadowed if d.id not in self._reported]
            self._reported = self._reported | {d.id for d in fresh}
        for declaration in fresh:
            try:
                company = company_hash(declaration.company, self._secret())
            except Exception:  # the secret could not be read: the next read reports it
                with self._lock:
                    self._reported = self._reported - {declaration.id}
                continue
            observability.emit(
                SHADOWED_EVENT,
                component=Component.CAREERS,
                level="warning",
                status="shadowed",
                payload={
                    "entry_id": str(declaration.id),
                    "company": company,
                    "kind": "" if declaration.entry is None else declaration.entry.kind.value,
                },
            )
