"""The values of an Offer's expected field list, read from the confirmed CV (story 3.3).

:class:`FieldListValues` fills each identity, contact and link field of an :class:`AtsTarget`
from the latest confirmed CV header, and the CV file field with the host path of the ``.docx``
of the Offer's latest frozen package version (story 3.10A), only once that file exists. It only
reads: nothing is written or fetched, and neither the CV nor the Offer's text reaches any
output.

A store failure while reading the CV leaves the list unfilled, and one while reading the frozen
versions leaves the CV file empty, so the Offer detail still answers; each is recorded as
``offer.field_values_failed``, with the error's class only.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.ats import AtsTarget, with_values
from propulse.domain.components import Component
from propulse.domain.cv import CvDocument
from propulse.domain.inputs import InputVersion
from propulse.ports.errors import StoreError

FIELD_VALUES_FAILED_EVENT: Final = "offer.field_values_failed"

type CurrentCv = Callable[[], InputVersion | None]
type ExportedCv = Callable[[UUID, CvDocument], str | None]


class FieldListValues:
    """Fills a field list from the latest confirmed CV."""

    def __init__(self, current_cv: CurrentCv, exported_cv: ExportedCv) -> None:
        """Wire the reader.

        Args:
            current_cv: The latest confirmed CV version, or ``None`` before the first import;
                raises ``StoreError`` when the store cannot be read.
            exported_cv: The host path of the ``.docx`` of the Offer's latest frozen version,
                else of its unversioned export named after the confirmed CV, or ``None`` while
                there is none on disk; nothing is written. Raises ``StoreError`` when the
                store cannot be read.
        """
        self._current_cv = current_cv
        self._exported_cv = exported_cv

    def fill(self, offer_id: UUID, target: AtsTarget) -> AtsTarget:
        """``target`` with its values from the confirmed CV.

        Unchanged when no CV is confirmed or the store cannot be read; the CV file field stays
        empty while no package version of the Offer is frozen, or its file is missing.
        """
        try:
            version = self._current_cv()
        except StoreError as err:
            _record_failure(offer_id, err)
            return target
        if version is None:
            return target
        try:
            path = self._exported_cv(offer_id, version.cv_document)
        except StoreError as err:
            _record_failure(offer_id, err)
            path = None
        return with_values(target, version.cv_document.header, path or "")


def _record_failure(offer_id: UUID, err: StoreError) -> None:
    """Record that the field list's values could not be read, by the error's class."""
    observability.emit(
        FIELD_VALUES_FAILED_EVENT,
        component=Component.FIELD_ANTICIPATOR,
        level="error",
        offer_id=offer_id,
        status="failed",
        payload=observability.describe_error(err),
    )
