"""The board probes, registry declarations and the probe's state, in the store (story 8.6a).

:class:`StoreEmployerRegistry` implements
:class:`propulse.ports.employer_registry.EmployerRegistryRepository` on the domain unit of work,
over ``employer_probes``, ``employer_declarations``, ``probe_host_backoffs`` and ``probe_runs``,
and ``employer_entry_sitemaps`` (story 8.6b). Rows are append-only (migration ``0031`` and
``0032`` triggers) and come back oldest first, by id (UUIDv7, so
in the order written). A probe's matches and a declaration's entry and evidence are JSON.

The one deletion is :meth:`StoreEmployerRegistry.compact_negative_probes`, the documented
retention exception of migration ``0031``: ``not_found`` and ``unreachable`` rows past their
retry window, selected by the same SQL expression the delete trigger checks.

:class:`StoreAuditSecret` keeps the install's random secret the audit's keyed company hashes
use, under the ``registry_audit`` settings key, created on first use; it never leaves the
encrypted store and no route serves it.
"""

import json
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, String, Text, delete, func, literal_column, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse import observability
from propulse.adapters.store.append_only import PROBE_RETENTION_SQL
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.components import Component
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.ids import uuid7
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    HostBackoff,
    MatchedPosting,
    NewDeclaration,
    NewProbe,
    ProbeOutcome,
    Provenance,
    StoredProbe,
)
from propulse.observability import format_timestamp
from propulse.ports.employer_registry import EmployerRegistryRepository
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.settings import SettingsRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the employer registry proposals"
_WRITE_FAILED: Final = "the store failed to record the employer registry decision"
_ROW_INVALID: Final = "an employer registry row could not be read back"
_ROW_ERRORS: Final = (ValueError, TypeError, KeyError, json.JSONDecodeError)
UNREADABLE_SITEMAPS_EVENT: Final = "store.entry_sitemaps_unreadable"
SECRET_KEY: Final = "registry_audit"
SECRET_FIELD: Final = "hash_secret"
SECRET_BYTES: Final = 32


class EmployerProbeRow(StoreBase):
    """One ``employer_probes`` row."""

    __tablename__ = "employer_probes"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    company: Mapped[str] = mapped_column(Text)
    company_key: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    slug: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    matches: Mapped[str] = mapped_column(Text)
    run_key: Mapped[str] = mapped_column(Text)
    probed_at: Mapped[str] = mapped_column(Text)


class EmployerDeclarationRow(StoreBase):
    """One ``employer_declarations`` row."""

    __tablename__ = "employer_declarations"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    action: Mapped[str] = mapped_column(Text)
    provenance: Mapped[str] = mapped_column(Text)
    probe_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("employer_probes.id"), nullable=True
    )
    entry_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("employer_declarations.id"), nullable=True
    )
    company: Mapped[str] = mapped_column(Text)
    company_key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    entry: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[str] = mapped_column(Text)


class ProbeHostBackoffRow(StoreBase):
    """One ``probe_host_backoffs`` row."""

    __tablename__ = "probe_host_backoffs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    host: Mapped[str] = mapped_column(Text)
    http_status: Mapped[int] = mapped_column(Integer)
    until: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[str] = mapped_column(Text)


class ProbeRunRow(StoreBase):
    """One ``probe_runs`` row."""

    __tablename__ = "probe_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    run_key: Mapped[str] = mapped_column(Text)
    started_at: Mapped[str] = mapped_column(Text)


class EntrySitemapsRow(StoreBase):
    """One ``employer_entry_sitemaps`` row."""

    __tablename__ = "employer_entry_sitemaps"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    entry_id: Mapped[str] = mapped_column(Text, ForeignKey("employer_declarations.id"))
    host: Mapped[str] = mapped_column(Text)
    sitemaps: Mapped[str] = mapped_column(Text)
    found_at: Mapped[str] = mapped_column(Text)


type _Row = (
    EmployerProbeRow | EmployerDeclarationRow | ProbeHostBackoffRow | ProbeRunRow | EntrySitemapsRow
)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _matches_json(matches: Sequence[MatchedPosting]) -> str:
    return json.dumps(
        [
            {
                "offer_id": str(match.offer_id),
                "title": match.title,
                "location": match.location,
                "url": match.url,
                "similarity": match.similarity,
            }
            for match in matches
        ],
        ensure_ascii=False,
    )


def _matches(text: str) -> tuple[MatchedPosting, ...]:
    items: Any = json.loads(text)
    if not isinstance(items, list):
        raise TypeError("matches")
    return tuple(
        MatchedPosting(
            offer_id=UUID(str(item["offer_id"])),
            title=str(item["title"]),
            location=None if item["location"] is None else str(item["location"]),
            url=str(item["url"]),
            similarity=int(item["similarity"]),
        )
        for item in items
    )


def _entry_json(entry: Employer | None) -> str | None:
    if entry is None:
        return None
    return json.dumps(
        {
            "name": entry.name,
            "aliases": list(entry.aliases),
            "kind": entry.kind.value,
            "sitemaps": list(entry.sitemaps),
            "host": entry.host,
            "tenant": entry.tenant,
            "sites": list(entry.sites),
            "board": entry.board,
        },
        ensure_ascii=False,
    )


def _optional(value: object) -> str | None:
    return None if value is None else str(value)


def _entry(text: str | None) -> Employer | None:
    if text is None:
        return None
    raw: Mapping[str, Any] = json.loads(text)
    return Employer(
        name=str(raw["name"]),
        aliases=tuple(str(alias) for alias in raw["aliases"]),
        kind=AtsKind(raw["kind"]),
        sitemaps=tuple(str(url) for url in raw["sitemaps"]),
        host=_optional(raw["host"]),
        tenant=_optional(raw["tenant"]),
        sites=tuple(str(site) for site in raw["sites"]),
        board=_optional(raw["board"]),
    )


def to_probe(row: EmployerProbeRow) -> StoredProbe:
    """Rebuild the stored probe from ``row``.

    Raises:
        StoreError: The row does not hold a valid probe. The message names no content.
    """
    try:
        return StoredProbe(
            company=row.company,
            company_key=row.company_key,
            kind=AtsKind(row.kind),
            slug=row.slug,
            outcome=ProbeOutcome(row.outcome),
            cause=row.cause,
            matches=_matches(row.matches),
            run_key=row.run_key,
            id=UUID(row.id),
            probed_at=row.probed_at,
        )
    except _ROW_ERRORS as err:
        raise StoreError(_ROW_INVALID) from err


def to_declaration(row: EmployerDeclarationRow) -> Declaration:
    """Rebuild the stored declaration from ``row``.

    Raises:
        StoreError: The row does not hold a valid declaration. The message names no content.
    """
    try:
        action = DeclarationAction(row.action)
        entry = _entry(row.entry)
        if (action is DeclarationAction.EXCLUDED) != (entry is None):
            raise ValueError("entry")
        return Declaration(
            action=action,
            provenance=Provenance(row.provenance),
            company=row.company,
            entry=entry,
            evidence=_matches(row.evidence),
            probe_id=None if row.probe_id is None else UUID(row.probe_id),
            entry_id=None if row.entry_id is None else UUID(row.entry_id),
            id=UUID(row.id),
            decided_at=row.decided_at,
        )
    except _ROW_ERRORS as err:
        raise StoreError(_ROW_INVALID) from err


def _latest_sitemaps(
    declarations: Sequence[Declaration], records: Sequence[tuple[str, str, str, str]]
) -> dict[UUID, tuple[str, ...]]:
    """Each active accepted entry's latest sitemaps naming its own host; bad rows skipped."""
    revoked = {d.entry_id for d in declarations if d.action is DeclarationAction.REVOKED}
    hosts = {
        d.id: (d.entry.host or "").casefold()
        for d in declarations
        if d.action is DeclarationAction.ACCEPTED and d.entry is not None and d.id not in revoked
    }
    latest: dict[UUID, tuple[str, ...]] = {}
    for record_id, entry_id, host, text in records:
        try:
            owner = UUID(entry_id)
            items: Any = json.loads(text)
            if not isinstance(items, list):
                raise TypeError("sitemaps")
            sitemaps = tuple(str(item) for item in items)
        except _ROW_ERRORS as err:
            observability.emit(
                UNREADABLE_SITEMAPS_EVENT,
                component=Component.STORE,
                level="error",
                status="skipped",
                payload={"row_id": record_id, **observability.describe_error(err)},
            )
            continue
        if hosts.get(owner) == host.casefold():
            latest[owner] = sitemaps
    return latest


class StoreEmployerRegistry:
    """Appends board probes, declarations, back-offs and runs, and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for the rows' timestamps.
        """
        self._sessions = sessions
        self._clock = clock

    def add_probe(self, probe: NewProbe) -> StoredProbe:
        """Append ``probe`` (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        row = EmployerProbeRow(
            id=str(uuid7()),
            company=probe.company,
            company_key=probe.company_key,
            kind=probe.kind.value,
            slug=probe.slug,
            outcome=probe.outcome.value,
            cause=probe.cause,
            matches=_matches_json(probe.matches),
            run_key=probe.run_key,
            probed_at=format_timestamp(self._clock()),
        )
        stored = to_probe(row)  # read before the commit expires the row
        self._write(row)
        return stored

    def probes(self) -> list[StoredProbe]:
        """Every probe, oldest first (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a row that does not read back.
        """
        return [to_probe(row) for row in self._read_all(EmployerProbeRow)]

    def probe(self, probe_id: UUID) -> StoredProbe | None:
        """One probe by id, or ``None`` (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a row that does not read back.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.get(EmployerProbeRow, str(probe_id))
                return None if row is None else to_probe(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def add_declaration(self, declaration: NewDeclaration) -> Declaration:
        """Append ``declaration`` (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure (a proposal decided twice, an entry revoked twice, a
                revocation naming no accepted row); nothing was written.
        """
        entry = declaration.entry
        row = EmployerDeclarationRow(
            id=str(uuid7()),
            action=declaration.action.value,
            provenance=declaration.provenance.value,
            probe_id=None if declaration.probe_id is None else str(declaration.probe_id),
            entry_id=None if declaration.entry_id is None else str(declaration.entry_id),
            company=declaration.company,
            company_key=declaration.company_key,
            name=declaration.company if entry is None else entry.name,
            entry=_entry_json(entry),
            evidence=_matches_json(declaration.evidence),
            decided_at=format_timestamp(self._clock()),
        )
        stored = to_declaration(row)  # read before the commit expires the row
        self._write(row)
        return stored

    def declarations(self) -> list[Declaration]:
        """Every declaration, oldest first (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a row that does not read back.
        """
        return [to_declaration(row) for row in self._read_all(EmployerDeclarationRow)]

    def add_backoff(self, backoff: HostBackoff) -> None:
        """Append a host's back-off (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        self._write(
            ProbeHostBackoffRow(
                id=str(uuid7()),
                host=backoff.host,
                http_status=backoff.http_status,
                until=backoff.until,
                observed_at=format_timestamp(self._clock()),
            )
        )

    def backoffs(self) -> dict[str, str]:
        """Each host's latest back-off, until when (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        return {row.host: row.until for row in self._read_all(ProbeHostBackoffRow)}

    def start_run(self, run_key: str) -> str:
        """Record a probe run as started now; answer when (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        started = format_timestamp(self._clock())
        self._write(ProbeRunRow(id=str(uuid7()), run_key=run_key, started_at=started))
        return started

    def last_run_at(self) -> str | None:
        """When the latest probe run started, or ``None`` (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                found: str | None = uow.session.scalar(select(func.max(ProbeRunRow.started_at)))
                return found
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def add_entry_sitemaps(self, entry_id: UUID, host: str, sitemaps: tuple[str, ...]) -> None:
        """Record the sitemaps the accepted entry ``entry_id`` found on ``host`` (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure (an ``entry_id`` naming no accepted entry); nothing
                was written.
        """
        self._write(
            EntrySitemapsRow(
                id=str(uuid7()),
                entry_id=str(entry_id),
                host=host,
                sitemaps=json.dumps(list(sitemaps), ensure_ascii=False),
                found_at=format_timestamp(self._clock()),
            )
        )

    def entry_sitemaps(self) -> dict[UUID, tuple[str, ...]]:
        """Each active accepted entry's latest recorded sitemaps (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a declaration that does not read back.
        """
        return self.registry_state()[1]

    def registry_state(self) -> tuple[list[Declaration], dict[UUID, tuple[str, ...]]]:
        """Every declaration and each entry's latest sitemaps, read in one session (see the port).

        A sitemaps row is kept only for an active accepted entry whose host it names; a row
        that does not read back is skipped and emitted as ``store.entry_sitemaps_unreadable``,
        never failing the read.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a declaration that does not read back.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                rows = list(
                    uow.session.scalars(
                        select(EmployerDeclarationRow).order_by(EmployerDeclarationRow.id)
                    )
                )
                records = list(
                    uow.session.scalars(select(EntrySitemapsRow).order_by(EntrySitemapsRow.id))
                )
                declarations = [to_declaration(row) for row in rows]
                pairs = [
                    (record.id, record.entry_id, record.host, record.sitemaps) for record in records
                ]
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return declarations, _latest_sitemaps(declarations, pairs)

    def compact_negative_probes(self) -> int:
        """Delete the ``not_found`` and ``unreachable`` rows past their retry window.

        Migration ``0031``'s documented retention exception: the delete trigger allows exactly
        the rows :data:`~propulse.adapters.store.append_only.PROBE_RETENTION_SQL` selects.

        Returns:
            How many rows were deleted.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was deleted.
        """
        condition = literal_column(PROBE_RETENTION_SQL, String)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                result = uow.session.execute(delete(EmployerProbeRow).where(condition))
                uow.commit()
                return int(getattr(result, "rowcount", 0) or 0)
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def _write(self, row: _Row) -> None:
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def _read_all[
        Row: (
            EmployerProbeRow,
            EmployerDeclarationRow,
            ProbeHostBackoffRow,
            EntrySitemapsRow,
        )
    ](self, table: type[Row]) -> list[Row]:
        try:
            with self._sessions.unit_of_work() as uow:
                rows = list(uow.session.scalars(select(table).order_by(table.id)))
                for row in rows:
                    uow.session.expunge(row)
                return rows
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


class StoreAuditSecret:
    """The install's random secret for the audit's keyed hashes, created on first use."""

    def __init__(self, settings: SettingsRepository) -> None:
        """Bind the settings store the secret is kept in."""
        self._settings = settings
        self._lock = threading.Lock()
        self._secret: bytes | None = None

    def __call__(self) -> bytes:
        """The secret: read once, or created and stored on first use.

        Raises:
            StoreError: The store could not be read or written.
        """
        with self._lock:
            if self._secret is not None:
                return self._secret
            document = self._settings.read(SECRET_KEY)
            stored = document.get(SECRET_FIELD) if isinstance(document, dict) else None
            if not isinstance(stored, str) or not stored:
                _, written = self._settings.update(
                    SECRET_KEY, {SECRET_FIELD: secrets.token_hex(SECRET_BYTES)}
                )
                stored = str(written[SECRET_FIELD])
            self._secret = bytes.fromhex(stored)
            return self._secret


# mypy --strict checks here that the store satisfies the port.
_EMPLOYER_REGISTRY_PORT: Final[type[EmployerRegistryRepository]] = StoreEmployerRegistry
