"""One imported version of Bruno's inputs: the CV, its claims, the profile and voice samples.

Versions are append-only: an import creates a new one and never changes an earlier one, and
later artifacts record which version produced them.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from propulse.domain.claims import ClaimSet
from propulse.domain.cv import CvDocument, CvSummary
from propulse.domain.profile import Profile


class NewInputVersion(BaseModel):
    """A confirmed import, before the store numbers it.

    Attributes:
        source_hash: The short hash of the source texts (the CV's, then each voice sample's).
        cv_document: The CV.
        claim_set: Its claims.
        profile: Its profile.
        voice_samples: The voice sample texts, verbatim.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_hash: str
    cv_document: CvDocument
    claim_set: ClaimSet
    profile: Profile
    voice_samples: tuple[str, ...] = ()


class InputVersion(NewInputVersion):
    """A stored version.

    Attributes:
        version: 1 for the first import, then monotonic.
        imported_at: UTC ISO-8601 with a trailing ``Z``.
    """

    version: int
    imported_at: str


class AddOutcome(BaseModel):
    """What adding a version did.

    Attributes:
        version: The version now current: the new one, or the existing one when unchanged.
        created: ``False`` when the source hash equals the current version's, so nothing
            was added.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: InputVersion
    created: bool


class DraftStarted(BaseModel):
    """An import waiting for Bruno's confirmation.

    Attributes:
        draft_id: The UUIDv7 to confirm it with; single-use, and valid for 15 minutes.
        summary: What the import found.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    draft_id: UUID
    summary: CvSummary


type ConfirmStatus = Literal["created", "unchanged"]


type KeptReason = Literal["changed", "outside_inbox", "delete_failed"]


class KeptFile(BaseModel):
    """A source file the confirmation did not delete.

    Attributes:
        name: The file's name; ``voice/<name>`` for a voice sample.
        reason: ``changed`` since the import read it, ``outside_inbox``, or ``delete_failed``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    reason: KeptReason


class ConfirmResult(BaseModel):
    """What a confirmation did.

    Attributes:
        status: ``created`` for a new version; ``unchanged`` when the source hash equals the
            current version's, so no version was added.
        version: The version now current.
        previous_version: The version current before, or ``None`` on the first import.
        claim_count: Its claim count.
        claims_added: Claims whose fingerprint the previous version did not have.
        claims_removed: Claims of the previous version this one no longer has.
        orphaned_required: Fingerprints flagged ``required`` that match no current claim.
        removed: The source files deleted, by name (``voice/<name>`` for voice samples).
        kept: The source files left in place, and why.
        source_deleted: Whether every source file was deleted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ConfirmStatus
    version: int
    previous_version: int | None = None
    claim_count: int
    claims_added: int = 0
    claims_removed: int = 0
    orphaned_required: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    kept: tuple[KeptFile, ...] = ()
    source_deleted: bool
