"""What the API asks of the thin slice (story 3.1): adapt an Offer's CV, then package it.

:meth:`OfferPackage.adapt` runs the adaptation stage synchronously. :meth:`OfferPackage.package`
exports the Offer's current adaptation to its ``.docx`` file and assembles the clipboard block
from it in one call, so the file on disk and the block always describe the same adaptation
(AD-15): an export failure returns no block. :meth:`OfferPackage.preview` assembles the same
block for the package page without writing anything. The block is assembled here, on the
server; the browser only writes it to the clipboard.

The current adaptation is the newest one built from the current CV version in the Offer's
current ``target_language``: an adaptation of an older CV, or in another language, is stale
and never packaged.

Entries: ``offer.exported`` (the file's hash and host path), ``offer.export_failed``, and
``offer.package_viewed`` when Bruno opens the package page. None carries the block or the CV.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import Adaptation
from propulse.domain.components import Component
from propulse.domain.export import ClipboardBlock
from propulse.domain.offers import Offer
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import NO_CV, cv_hash
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.errors import (
    AdaptationStale,
    ExportFailed,
    NoCvImported,
    NotAdapted,
    OfferNotScored,
)
from propulse.ports.export import CvExporter
from propulse.ports.inputs import InputsRepository
from propulse.ports.scoring import ScoreRepository

EXPORTED_EVENT: Final = "offer.exported"
EXPORT_FAILED_EVENT: Final = "offer.export_failed"
VIEWED_EVENT: Final = "offer.package_viewed"
MAX_PAYLOAD_TEXT: Final = 200
ELLIPSIS: Final = "…"

type Find = Callable[[UUID | int], Offer]
type Adapt = Callable[..., StageResult[Adaptation]]


def _shown(path: str) -> str:
    """``path`` for a payload: whole when short enough, else its end after an ellipsis."""
    if len(path) <= MAX_PAYLOAD_TEXT:
        return path
    return ELLIPSIS + path[-(MAX_PAYLOAD_TEXT - len(ELLIPSIS)) :]


@dataclass(frozen=True)
class Package:
    """An Offer's package: the adaptation, its block and the file the block names.

    Attributes:
        offer: The Offer.
        adaptation: The adaptation packaged.
        block: The clipboard block.
        host_path: The file's host path.
        file_hash: The written file's hash; ``None`` for a preview, which writes nothing.
    """

    offer: Offer
    adaptation: Adaptation
    block: ClipboardBlock
    host_path: str
    file_hash: str | None = None


class OfferPackage:
    """Adapts an Offer's CV on demand and packages the current adaptation."""

    def __init__(
        self,
        find: Find,
        adapt: Adapt,
        adaptations: AdaptationRepository,
        exporter: CvExporter,
        *,
        inputs: InputsRepository,
        scores: ScoreRepository,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            adapt: The adaptation stage's ``run(offer, force=...)``.
            adaptations: The stored adaptations.
            exporter: Writes the adapted CV to its file.
            inputs: The CV versions, for the current one.
            scores: The Scores, for the current ``target_language``.
        """
        self._find = find
        self._adapt = adapt
        self._adaptations = adaptations
        self._exporter = exporter
        self._inputs = inputs
        self._scores = scores

    def adapt(
        self, ref: UUID | int, *, force: bool = False
    ) -> tuple[Offer, StageResult[Adaptation]]:
        """Adapt the current CV to the Offer ``ref`` now.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        return offer, self._adapt(offer, force=force)

    def _current(self, ref: UUID | int) -> tuple[Offer, Adaptation]:
        """The Offer and its adaptation of the current CV in the current language.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            NotAdapted: It was never adapted.
            AdaptationStale: Every adaptation used another CV version or language.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        score = self._scores.current([offer.id]).get(offer.id)
        if score is None:
            raise OfferNotScored(offer.display_no)
        cv = self._inputs.current()
        if cv is None:
            raise NoCvImported(NO_CV)
        found = self._adaptations.latest_matching(
            offer.id, cv_version=cv.version, target_language=score.target_language
        )
        if found is not None:
            return offer, found
        if self._adaptations.current(offer.id) is None:
            raise NotAdapted(offer.display_no)
        raise AdaptationStale(offer.display_no)

    def preview(self, ref: UUID | int) -> Package:
        """The block of the current adaptation, naming where its file goes; nothing is written.

        Recorded as Bruno opening the package page.

        Raises:
            Whatever :meth:`_current` raises.
        """
        offer, adaptation = self._current(ref)
        host = self._exporter.host_path(offer.id)
        observability.emit(
            VIEWED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            run_key=adaptation.run_key,
            input_hash=cv_hash(adaptation.cv_document),
            status="ok",
        )
        block = ClipboardBlock.of(adaptation.cv_document.header, host)
        return Package(offer, adaptation, block, host)

    def package(self, ref: UUID | int) -> Package:
        """Export the Offer's current adaptation and assemble its block, in one call.

        Raises:
            Whatever :meth:`_current` raises; nothing was then written.
            ExportFailed: The file could not be written; no block was assembled.
        """
        offer, adaptation = self._current(ref)
        try:
            export = self._exporter.export(
                offer.id, adaptation.cv_document, adaptation.target_language
            )
        except ExportFailed as err:
            observability.emit(
                EXPORT_FAILED_EVENT,
                component=Component.PACKAGE_ASSEMBLER,
                level="error",
                offer_id=offer.id,
                run_key=adaptation.run_key,
                input_hash=cv_hash(adaptation.cv_document),
                status="failed",
                payload=observability.describe_error(err),
            )
            raise
        observability.emit(
            EXPORTED_EVENT,
            component=Component.PACKAGE_ASSEMBLER,
            offer_id=offer.id,
            run_key=adaptation.run_key,
            input_hash=cv_hash(adaptation.cv_document),
            output_hash=export.file_hash,
            status="ok",
            payload={"file_hash": export.file_hash, "host_path": _shown(export.host_path)},
            detail={"host_path": export.host_path},
        )
        block = ClipboardBlock.of(adaptation.cv_document.header, export.host_path)
        return Package(offer, adaptation, block, export.host_path, export.file_hash)
