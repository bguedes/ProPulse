"""The CV inputs service: drafts held in memory, confirmation, and the claims' flags.

The serving process is the only writer (AD-13), so the import runs here, behind the API, and
the CLI is a client of it. Imports run one at a time. A draft lives in process memory only,
under a UUIDv7, for 15 minutes; it is single-use, and Bruno may discard it. Every call first
drops expired drafts.

Confirming persists the version, append-only, then deletes the source file and the voice
files: no plaintext copy of the CV stays behind. A file is deleted only when its bytes still
hash as they did at import, and only where the injected ``discard`` allows (the inbox); any
other file is kept and reported. Confirms are serialised, so the version read and insert
cannot race.

An import that fails for any reason but an unfaithful copy (which the stage records itself)
emits ``cv.import_failed`` with the error's type only.
"""

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal
from uuid import UUID

from propulse import observability
from propulse.domain.claims import ClaimStatus, with_requirements
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.domain.inputs import (
    AddOutcome,
    ConfirmResult,
    DraftStarted,
    InputVersion,
    KeptFile,
    KeptReason,
)
from propulse.pipeline.cv_import import CvDraft, CvImportStage
from propulse.ports.errors import (
    ClaimNotFound,
    CvNotFaithful,
    DocumentUnreadable,
    DraftNotFound,
    ImportInProgress,
    NoCvImported,
)
from propulse.ports.inputs import CvSource, InputsRepository

DRAFT_TTL_SECONDS: Final = 15 * 60.0
CONFIRMED_EVENT: Final = "cv.import_confirmed"
DECLINED_EVENT: Final = "cv.import_declined"
EXPIRED_EVENT: Final = "cv.import_expired"
REQUIREMENT_EVENT: Final = "cv.claim_requirement_changed"
IMPORT_FAILED_EVENT: Final = "cv.import_failed"
_NO_DRAFT: Final = "no pending CV import has this id: it expired, was confirmed, or never existed"
_NO_CV: Final = "no CV has been imported yet: run `uv run python -m companion cv import`"
_NO_CLAIM: Final = "the current CV version has no claim with this fingerprint"
_BUSY: Final = "another CV import is running: wait for it to finish, then try again"

type Digest = Callable[[Path], str]
type Discard = Callable[[Path], bool]


@dataclass(frozen=True)
class _Pending:
    draft: CvDraft
    source: CvSource
    digests: Mapping[Path, str]
    created: float


HAND_OVER_FAILED_EVENT: Final = "cv.confirm_hand_over_failed"


def _nothing() -> None:
    return None


class CvInputsService:
    """Runs the import, holds drafts, confirms or discards them, and lists and flags claims."""

    def __init__(
        self,
        stage: CvImportStage,
        repository: InputsRepository,
        locate: Callable[[], CvSource],
        discard: Discard,
        digest: Digest,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = DRAFT_TTL_SECONDS,
        on_confirmed: Callable[[], None] = _nothing,
    ) -> None:
        """Wire the service.

        Args:
            stage: The import stage.
            repository: The versioned inputs store.
            locate: Resolves the CV file and the voice files, at each import.
            discard: Deletes one source file and returns ``True``, or returns ``False`` when
                the file lies outside the inbox and was kept; raises ``OSError`` when the
                delete failed.
            digest: The short hash of a file's bytes; raises ``OSError`` when unreadable.
            clock: A monotonic clock in seconds, for the drafts' lifetime.
            ttl: How long a draft may be confirmed, in seconds.
            on_confirmed: Called once a confirmation created a new version (the background
                Scorer queues the Offers now stale); whatever it raises is emitted, never
                raised.
        """
        self._stage = stage
        self._repository = repository
        self._locate = locate
        self._discard = discard
        self._digest = digest
        self._clock = clock
        self._ttl = ttl
        self._on_confirmed = on_confirmed
        self._lock = threading.Lock()
        self._importing = threading.Lock()
        self._drafts: dict[UUID, _Pending] = {}

    def start_import(self) -> DraftStarted:
        """Run the stage on the configured CV and hold the draft.

        Returns:
            The draft id and the summary.

        Raises:
            ImportInProgress: Another import is running.
            AmbiguousSource: Both a DOCX and a PDF CV are in the inbox.
            DocumentUnreadable: A file could not be read.
            CvNotFaithful: The model did not copy the CV verbatim.
            LlmError: No model produced a document.
        """
        self._sweep()
        try:
            draft, source, digests = self._run_import()
        except CvNotFaithful:  # the stage recorded cv.import_rejected
            raise
        except Exception as err:
            observability.emit(
                IMPORT_FAILED_EVENT,
                component=Component.CV_ADAPTER,
                level="warning",
                status="failed",
                payload=observability.describe_error(err),
            )
            raise
        draft_id = uuid7()
        with self._lock:
            pending = _Pending(draft, source, digests, self._clock())
            self._drafts = {**self._drafts, draft_id: pending}
        return DraftStarted(draft_id=draft_id, summary=draft.summary())

    def _run_import(self) -> tuple[CvDraft, CvSource, dict[Path, str]]:
        """One import at a time: locate, fingerprint and convert the source files."""
        if not self._importing.acquire(blocking=False):
            raise ImportInProgress(_BUSY)
        try:
            source = self._locate()
            digests = {path: self._digest_or_unreadable(path) for path in source.files()}
            current = self._repository.current()
            # an absent voice folder carries the samples forward, an empty one drops them
            carried = () if current is None or source.voice_folder else current.voice_samples
            draft = self._stage.run(
                source.cv, source.voice, source_digest=digests[source.cv], carried_voice=carried
            )
        finally:
            self._importing.release()
        return draft, source, digests

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        """Persist the draft, then delete its unchanged source files; the id is then spent.

        Args:
            draft_id: The id :meth:`start_import` returned.

        Returns:
            What was persisted, how it differs from the previous version, and which source
            files were deleted or kept.

        Raises:
            DraftNotFound: No live draft has this id.
            StoreError: The version could not be written; the draft stays confirmable.
        """
        with self._lock:
            self._expire()
            pending = self._drafts.get(draft_id)
            if pending is None:
                raise DraftNotFound(_NO_DRAFT)
            previous = self._repository.current()
            flags = self._repository.requirements()  # read first: once written, the id is spent
            outcome = self._repository.add_version(pending.draft.as_version())
            self._drafts = {key: value for key, value in self._drafts.items() if key != draft_id}
        removed, kept = self._discard_all(pending)
        result = _result(outcome, previous, flags, removed, kept)
        observability.emit(
            CONFIRMED_EVENT,
            component=Component.CV_ADAPTER,
            actor="bruno",
            input_hash=outcome.version.source_hash,
            status=result.status,
            payload={
                "version": result.version,
                "claim_count": result.claim_count,
                "claims_added": result.claims_added,
                "claims_removed": result.claims_removed,
                "orphaned_required_count": len(result.orphaned_required),
                "removed_count": len(removed),
                "kept_count": len(kept),
            },
        )
        if result.status == "created":
            self._hand_over()
        return result

    def _hand_over(self) -> None:
        try:
            self._on_confirmed()
        except Exception as err:  # the version is stored: the caller must not see this
            observability.emit(
                HAND_OVER_FAILED_EVENT,
                component=Component.CV_ADAPTER,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )

    def discard_draft(self, draft_id: UUID) -> None:
        """Drop a draft Bruno declined; nothing is stored and no file is touched.

        Raises:
            DraftNotFound: No live draft has this id.
        """
        with self._lock:
            self._expire()
            pending = self._drafts.get(draft_id)
            if pending is None:
                raise DraftNotFound(_NO_DRAFT)
            self._drafts = {key: value for key, value in self._drafts.items() if key != draft_id}
        observability.emit(
            DECLINED_EVENT,
            component=Component.CV_ADAPTER,
            actor="bruno",
            status="declined",
            payload={"claim_count": len(pending.draft.claims.claims)},
        )

    def claims(self) -> list[ClaimStatus]:
        """The current version's claims with their ``required`` flags.

        A claim Bruno never flagged takes its kind's default: positions, education entries and
        languages are required, the other kinds are not (story 3.4).

        Raises:
            NoCvImported: No version exists.
        """
        self._sweep()
        current = self._current()
        return with_requirements(current.claim_set, self._repository.requirements())

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        """Set the ``required`` flag of one claim of the current version.

        Args:
            fingerprint: The claim's fingerprint.
            required: The new flag.

        A flag that matches no claim of the current version (an orphan a new version left
        behind) may be cleared, never set.

        Returns:
            The claim with its new flag; a cleared orphan has no kind and no text.

        Raises:
            NoCvImported: No version exists.
            ClaimNotFound: The current version has no such claim, and no flag to clear.
        """
        self._sweep()
        current = self._current()
        matches = [claim for claim in current.claim_set.claims if claim.fingerprint == fingerprint]
        orphan = not matches
        if orphan and (required or fingerprint not in self._repository.requirements()):
            raise ClaimNotFound(_NO_CLAIM)
        self._repository.set_required(fingerprint, required)
        observability.emit(
            REQUIREMENT_EVENT,
            component=Component.CV_ADAPTER,
            actor="bruno",
            payload={"required": required, "version": current.version, "orphan": orphan},
            detail={"fingerprint": fingerprint},
        )
        if orphan:
            return ClaimStatus(fingerprint=fingerprint, kind=None, text="", required=False)
        claim = matches[0]
        return ClaimStatus(
            fingerprint=claim.fingerprint, kind=claim.kind, text=claim.text, required=required
        )

    def _current(self) -> InputVersion:
        current = self._repository.current()
        if current is None:
            raise NoCvImported(_NO_CV)
        return current

    def _sweep(self) -> None:
        with self._lock:
            self._expire()

    def _expire(self) -> None:
        """Drop every draft older than the lifetime, and record how many; under the lock."""
        now = self._clock()
        live = {
            key: value for key, value in self._drafts.items() if now - value.created < self._ttl
        }
        expired = len(self._drafts) - len(live)
        self._drafts = live
        if expired:
            observability.emit(
                EXPIRED_EVENT,
                component=Component.CV_ADAPTER,
                status="expired",
                payload={"expired_count": expired},
            )

    def _digest_or_unreadable(self, path: Path) -> str:
        try:
            return self._digest(path)
        except OSError as err:
            raise DocumentUnreadable(f"{path.name} was not found or cannot be read") from err

    def _discard_all(self, pending: _Pending) -> tuple[tuple[str, ...], tuple[KeptFile, ...]]:
        """Delete each source file still as it was read; name what was removed and kept."""
        removed: list[str] = []
        kept: list[KeptFile] = []
        for path in pending.source.files():
            label = pending.source.label(path)
            reason = self._discard_one(path, pending.digests[path])
            if reason is None:
                removed.append(label)
            elif reason != "gone":
                kept.append(KeptFile(name=label, reason=reason))
        return tuple(removed), tuple(kept)

    def _discard_one(self, path: Path, digest: str) -> KeptReason | Literal["gone"] | None:
        """``None`` once deleted, ``gone`` when already absent, or why the file was kept."""
        try:
            if self._digest(path) != digest:
                return "changed"
        except DocumentUnreadable:  # grew past the size limit since the import read it
            return "changed"
        except FileNotFoundError:
            return "gone"
        except OSError:
            return "delete_failed"
        try:
            return None if self._discard(path) else "outside_inbox"
        except OSError:
            return "delete_failed"


def _result(
    outcome: AddOutcome,
    previous: InputVersion | None,
    flags: Mapping[str, bool],
    removed: tuple[str, ...],
    kept: tuple[KeptFile, ...],
) -> ConfirmResult:
    """Compare the version now current with the one before, and report the files."""
    version = outcome.version
    now = version.claim_set.fingerprints()
    before = previous.claim_set.fingerprints() if previous is not None else frozenset()
    changed = outcome.created
    return ConfirmResult(
        status="created" if outcome.created else "unchanged",
        version=version.version,
        previous_version=None if previous is None else previous.version,
        claim_count=len(version.claim_set.claims),
        claims_added=len(now - before) if changed else 0,
        claims_removed=len(before - now) if changed else 0,
        orphaned_required=tuple(
            sorted(key for key, value in flags.items() if value and key not in now)
        ),
        removed=removed,
        kept=kept,
        source_deleted=not kept,
    )
