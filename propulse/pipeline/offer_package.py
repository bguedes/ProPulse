"""What the API asks of the thin slice (story 3.1): adapt an Offer's CV, then package it.

:meth:`OfferPackage.adapt` runs the adaptation stage synchronously. :meth:`OfferPackage.package`
exports the Offer's current adaptation to its ``.docx`` and ``.pdf`` files and assembles the
clipboard block from it in one call, so the files on disk and the block always describe the same
adaptation (AD-15): an export failure returns no block. :meth:`OfferPackage.preview` assembles
the same block for the package page without writing anything. The block is assembled here, on the
server; the browser only writes it to the clipboard.

The current adaptation is the newest one stored under the run key the adaptation stage would
use now (:meth:`AdaptStage.cache_key`), which follows the Offer's text, its current
``target_language``, the current CV version and the stage's prompt and CV_ADAPTER chain: an
adaptation of an older CV, in another language, of text pasted since, or made by another
prompt or chain is stale and never packaged. Changing ``adapt.md`` therefore makes every
existing adaptation stale until ``offer adapt`` runs again.

Only gated adaptations are packaged (story 3.4). When no adaptation is stored under that key but
a rejection is, :meth:`OfferPackage.package` refuses with :class:`AdaptationRejected`, and
:meth:`OfferPackage.preview` returns the rejection, for the page to quote its claims. A passed
adaptation under the key always wins over a rejection, a later forced one included. An
adaptation stored with tone flags (story 3.5: it passed the claim check but never the tone
gate) is packaged like any other, and so is one missing matched keywords in its opening (story
3.6); its flags travel on the adaptation, for the page to list them above the Copy button. A
rejection by the language check (story 3.6) is refused like a claim rejection.

Entries: ``offer.exported`` (both files' hashes and host paths), ``offer.export_failed``, and
``offer.package_viewed`` when Bruno opens the package page (``rejected`` when it shows a
rejection, its payload the codes of the cause: ``claims_failed`` and ``detected_language``;
otherwise its payload counts the tone flags and missing keywords shown, and gives the CV's
structure: the checks passed, the checks run and the codes of those failed). None carries the
block, the CV, a claim, a banned phrase or a keyword.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import Adaptation, Rejection
from propulse.domain.components import Component
from propulse.domain.cv_structure import section_regularity
from propulse.domain.export import ClipboardBlock
from propulse.domain.offers import Offer
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import cv_hash
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
from propulse.ports.errors import AdaptationRejected, AdaptationStale, ExportFailed, NotAdapted
from propulse.ports.export import CvExporter

EXPORTED_EVENT: Final = "offer.exported"
EXPORT_FAILED_EVENT: Final = "offer.export_failed"
VIEWED_EVENT: Final = "offer.package_viewed"
STATUS_REJECTED: Final = "rejected"
MAX_PAYLOAD_TEXT: Final = 200
ELLIPSIS: Final = "…"

type Find = Callable[[UUID | int], Offer]
type Adapt = Callable[..., StageResult[Adaptation]]
type CacheKey = Callable[[Offer], str]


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
        host_path: The ``.docx``'s host path, the one the block names.
        file_hash: The written file's hash; ``None`` for a preview, which writes nothing.
        pdf_host_path: The ``.pdf``'s host path, beside the ``.docx``.
        pdf_file_hash: The written ``.pdf``'s hash; ``None`` for a preview.
    """

    offer: Offer
    adaptation: Adaptation
    block: ClipboardBlock
    host_path: str
    file_hash: str | None = None
    pdf_host_path: str = ""
    pdf_file_hash: str | None = None


@dataclass(frozen=True)
class RejectedPackage:
    """An Offer whose adaptation of the current inputs failed the claim check.

    Attributes:
        offer: The Offer.
        rejection: The rejection: the ungated CV, its findings and its drops.
    """

    offer: Offer
    rejection: Rejection


class OfferPackage:
    """Adapts an Offer's CV on demand and packages the current adaptation."""

    def __init__(
        self,
        find: Find,
        adapt: Adapt,
        adaptations: AdaptationRepository,
        exporter: CvExporter,
        *,
        cache_key: CacheKey,
        rejections: RejectionRepository,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            adapt: The adaptation stage's ``run(offer, force=...)``.
            adaptations: The stored adaptations.
            exporter: Writes the adapted CV to its file.
            cache_key: The stage's ``cache_key(offer)``: the run key an adaptation of the
                Offer would use now; raises the stage's precondition errors.
            rejections: The stored rejections, shown, never exported.
        """
        self._find = find
        self._adapt = adapt
        self._adaptations = adaptations
        self._exporter = exporter
        self._cache_key = cache_key
        self._rejections = rejections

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

    def current(self, offer: Offer) -> Adaptation | Rejection | None:
        """The outcome stored under the current key: the adaptation, else a rejection.

        Nothing is written or recorded (story 3.9A reads it for the Brief).

        Returns:
            The newest passed adaptation under the key the adaptation stage would use now,
            else the newest rejection under it, else ``None``.

        Raises:
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        key = self._cache_key(offer)
        found = self._adaptations.latest_cached(key)
        if found is not None:
            return found
        return self._rejections.latest_cached(key)

    def _outcome(self, ref: UUID | int) -> tuple[Offer, Adaptation | Rejection]:
        """The Offer and its outcome under the current key: the adaptation, else a rejection.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            NotAdapted: It was never adapted.
            AdaptationStale: Every adaptation was made under another run key: another CV
                version, language, Offer text, prompt or chain.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        outcome = self.current(offer)
        if outcome is not None:
            return offer, outcome
        if self._adaptations.current(offer.id) is None:
            raise NotAdapted(offer.display_no)
        raise AdaptationStale(offer.display_no)

    def _current(self, ref: UUID | int) -> tuple[Offer, Adaptation]:
        """The Offer and its gated adaptation of the current inputs, prompt and chain.

        Raises:
            Whatever :meth:`_outcome` raises.
            AdaptationRejected: The outcome under the current key is a rejection.
        """
        offer, outcome = self._outcome(ref)
        if isinstance(outcome, Rejection):
            raise AdaptationRejected(
                offer.display_no,
                claims=outcome.claims_failed,
                language=outcome.detected_language is not None,
            )
        return offer, outcome

    def preview(self, ref: UUID | int) -> Package | RejectedPackage:
        """The block of the current adaptation, naming where its file goes; nothing is written.

        A rejection is returned as it is, for the page to show; it has no block.
        Recorded as Bruno opening the package page.

        Raises:
            Whatever :meth:`_outcome` raises.
        """
        offer, outcome = self._outcome(ref)
        if isinstance(outcome, Rejection):
            observability.emit(
                VIEWED_EVENT,
                component=Component.API,
                actor="bruno",
                offer_id=offer.id,
                run_key=outcome.run_key,
                input_hash=cv_hash(outcome.cv_document),
                status=STATUS_REJECTED,
                payload={
                    "claims_failed": outcome.claims_failed,
                    "detected_language": outcome.detected_language,
                },
            )
            return RejectedPackage(offer, outcome)
        adaptation = outcome
        host = self._exporter.host_path(offer.id, adaptation.cv_document)
        pdf_host = self._exporter.pdf_host_path(offer.id, adaptation.cv_document)
        structure = section_regularity(adaptation.cv_document)
        observability.emit(
            VIEWED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            run_key=adaptation.run_key,
            input_hash=cv_hash(adaptation.cv_document),
            status="ok",
            payload={
                "tone_violations": len(adaptation.tone_violations),
                "missing_keywords": len(adaptation.missing_keywords),
                "structure_passed": structure.passed,
                "structure_checks": structure.checks,
                "structure_failed": list(structure.failed),
            },
        )
        block = ClipboardBlock.of(adaptation.cv_document.header, host)
        return Package(offer, adaptation, block, host, pdf_host_path=pdf_host)

    def package(self, ref: UUID | int) -> Package:
        """Export the Offer's current adaptation and assemble its block, in one call.

        Raises:
            Whatever :meth:`_current` raises; nothing was then written.
            ExportFailed: A file could not be rendered or written; no block was assembled.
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
            payload={
                "file_hash": export.file_hash,
                "host_path": _shown(export.host_path),
                "pdf_host_path": _shown(export.pdf_host_path),
                "pdf_file_hash": export.pdf_file_hash,
            },
            detail={"host_path": export.host_path, "pdf_host_path": export.pdf_host_path},
        )
        block = ClipboardBlock.of(adaptation.cv_document.header, export.host_path)
        return Package(
            offer,
            adaptation,
            block,
            export.host_path,
            export.file_hash,
            pdf_host_path=export.pdf_host_path,
            pdf_file_hash=export.pdf_file_hash,
        )
