"""Test doubles for the thin slice (story 3.1): adaptations, an exporter, an adapted CV."""

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.export import ExportResult
from propulse.domain.hashing import short_hash
from propulse.domain.offers import TargetLanguage
from propulse.domain.scoring import NewOfferScore
from propulse.observability import format_timestamp
from propulse.ports.errors import ExportFailed, StoreError
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.scoring import new_score

ADAPTED_MARKER: Final = "PROPULSE-ADAPTED-9c2"
"""A string only the adapted CV holds; it must never reach stdout."""
HOST_PATH: Final = "C:\\Users\\bruno\\ProPulse\\offers\\{offer_id}\\cv.docx"


def adapted_document(*, rewrite_header: bool = False) -> CvDocument:
    """The persona's CV as a model might adapt it: bullets reordered, a sentence rephrased.

    Args:
        rewrite_header: The model also rewrote the header, which the stage must undo.
    """
    source = faithful_document()
    first, *rest = source.experience
    reordered = first.model_copy(update={"bullets": tuple(reversed(first.bullets))})
    header = (
        CvHeader(name="Someone Else", headline="Invented", contacts=("fake@example.org",))
        if rewrite_header
        else source.header
    )
    return source.model_copy(
        update={
            "header": header,
            "summary": (f"{ADAPTED_MARKER} Architect of retrieval platforms.",),
            "experience": (reordered, *rest),
        }
    )


def score_in(offer_id: UUID, language: TargetLanguage = "en") -> NewOfferScore:
    """A Score for ``offer_id`` whose target language is ``language``."""
    return new_score(offer_id).model_copy(update={"target_language": language})


class MemoryAdaptations:
    """An in-memory :class:`AdaptationRepository`."""

    def __init__(self) -> None:
        self.rows: list[Adaptation] = []
        self.fail_add = False

    def add(self, adaptation: NewAdaptation) -> Adaptation:
        if self.fail_add or any(row.run_key == adaptation.run_key for row in self.rows):
            raise StoreError("the run key exists")
        stored = Adaptation(
            **adaptation.model_dump(),
            created_at=format_timestamp(datetime(2026, 9, 24, tzinfo=UTC)),
        )
        self.rows = [*self.rows, stored]
        return stored

    def latest_cached(self, cache_key: str) -> Adaptation | None:
        found = [row for row in self.rows if row.cache_key == cache_key]
        return found[-1] if found else None

    def latest_matching(
        self, offer_id: UUID, *, cv_version: int, target_language: TargetLanguage
    ) -> Adaptation | None:
        found = [
            row
            for row in self.rows
            if row.offer_id == offer_id
            and row.cv_version == cv_version
            and row.target_language == target_language
        ]
        return found[-1] if found else None

    def current(self, offer_id: UUID) -> Adaptation | None:
        found = [row for row in self.rows if row.offer_id == offer_id]
        return found[-1] if found else None


class FakeExporter:
    """Records each export; fails when told to."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.exported: list[tuple[UUID, CvDocument, TargetLanguage]] = []

    def host_path(self, offer_id: UUID) -> str:
        return HOST_PATH.format(offer_id=offer_id)

    def export(
        self, offer_id: UUID, document: CvDocument, target_language: TargetLanguage
    ) -> ExportResult:
        if self.fail:
            raise ExportFailed("the adapted CV could not be written")
        self.exported.append((offer_id, document, target_language))
        return ExportResult(
            host_path=self.host_path(offer_id), file_hash=short_hash(document.model_dump_json())
        )
