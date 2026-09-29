"""The export port: an adapted CV written to the data directory (AD-15, AD-20).

The exporter renders the :class:`CvDocument` to ``.docx`` (the default) and to ``.pdf``, both
from the same object, writes both under the data directory, then answers their paths as Bruno
sees them on the host. Path translation happens in the adapter behind
this port, and nowhere else.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.cv import CvDocument
from propulse.domain.export import ExportResult
from propulse.domain.offers import TargetLanguage


class CvExporter(Protocol):
    """Writes an Offer's adapted CV to its file."""

    def host_path(self, offer_id: UUID, document: CvDocument) -> str:
        """Where the Offer's ``.docx`` of ``document`` is, or will be, as Bruno sees it on the host.

        The file is named after ``document``'s header; nothing is written.
        """
        ...

    def pdf_host_path(self, offer_id: UUID, document: CvDocument) -> str:
        """Where the Offer's ``.pdf`` of ``document`` is, or will be, on the host; none written."""
        ...

    def export(
        self, offer_id: UUID, document: CvDocument, target_language: TargetLanguage
    ) -> ExportResult:
        """Render ``document`` to ``offers/<offer_id>/<Name> - CV.docx`` and ``.pdf``, replaced.

        Args:
            offer_id: The Offer.
            document: The adapted CV.
            target_language: The language it is written in, for the section labels.

        Returns:
            The ``.docx``'s host path and hash, and the ``.pdf``'s host path and hash.

        Raises:
            ExportFailed: A file could not be rendered or written; the message names no
                content. A rendering failure replaces neither file.
        """
        ...
