"""The export port: an adapted CV written to the data directory (AD-15, AD-20, AD-28).

The exporter renders the :class:`CvDocument` to ``.docx`` (the default) and to ``.pdf``, both
from the same object, writes both into the folder of one package version
(``offers/<offer_id>/v<N>/``), then answers their paths as Bruno sees them on the host. A
version's files are never written by another version. Path translation happens in the adapter
behind this port, and nowhere else.
"""

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from propulse.domain.cv import CvDocument
from propulse.domain.export import ExportResult
from propulse.domain.offers import TargetLanguage

type Place = Callable[[], None]
"""Renames a version's two staged files into its folder; raises ``ExportFailed``."""
type Record = Callable[[ExportResult, Place], None]
"""Records a version whose files are staged: it calls ``place`` before committing."""


class CvExporter(Protocol):
    """Writes each package version's adapted CV to its two files."""

    def host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        """Where version ``version``'s ``.docx`` of ``document`` is, or will be, on the host.

        The file is named after ``document``'s header; nothing is written.
        """
        ...

    def pdf_host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        """Where version ``version``'s ``.pdf`` is, or will be, on the host; none written."""
        ...

    def exists(self, offer_id: UUID, version: int, document: CvDocument) -> bool:
        """Whether version ``version``'s ``.docx`` of ``document`` is on disk."""
        ...

    def restore(
        self, offer_id: UUID, version: int, document: CvDocument, target_language: TargetLanguage
    ) -> int:
        """Write again the missing files of version ``version``; never replace an existing one.

        Returns:
            How many files were written: 0 when both exist.

        Raises:
            ExportFailed: A file could not be rendered or written.
        """
        ...

    def export(
        self,
        offer_id: UUID,
        version: int,
        document: CvDocument,
        target_language: TargetLanguage,
        *,
        record: Record | None = None,
    ) -> ExportResult:
        """Render ``document`` to ``offers/<offer_id>/v<version>/<Name> - CV.docx`` and ``.pdf``.

        Args:
            offer_id: The Offer.
            version: The package version.
            document: The adapted CV.
            target_language: The language it is written in, for the section labels.
            record: Called once both files are rendered and staged under temporary names,
                with the result and ``place``, which renames them into the version's folder;
                the caller commits its record only after ``place`` succeeded. Without it, the
                files are placed at once. A ``record`` is for a new version only.

        Returns:
            The ``.docx``'s host path and hash, and the ``.pdf``'s host path and hash.

        Raises:
            ValueError: A ``record`` was given for a version whose files already exist.
            ExportFailed: A file could not be rendered or written; the message names no
                content. A rendering failure writes nothing.
            Exception: Whatever ``record`` raised; no staged file is left, and a file it
                placed is removed.
        """
        ...
