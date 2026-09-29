"""The values of an Offer's expected field list, read from the confirmed CV (story 3.3).

:class:`FieldListValues` fills each identity, contact and link field of an :class:`AtsTarget`
from the latest confirmed CV header, and the CV file field with the host path of the Offer's
exported CV, only once that file exists. It only reads: nothing is written or fetched, and
neither the CV nor the Offer's text reaches any output.

A store failure while reading the CV leaves the list unfilled, so the Offer detail still
answers; it is recorded as ``offer.field_values_failed``, with the error's class only.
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
            exported_cv: The host path of the Offer's exported CV file, or ``None`` while no
                such file exists; nothing is written.
        """
        self._current_cv = current_cv
        self._exported_cv = exported_cv

    def fill(self, offer_id: UUID, target: AtsTarget) -> AtsTarget:
        """``target`` with its values from the confirmed CV.

        Unchanged when no CV is confirmed or the store cannot be read; the CV file field stays
        empty while the Offer's CV is not exported.
        """
        try:
            version = self._current_cv()
        except StoreError as err:
            observability.emit(
                FIELD_VALUES_FAILED_EVENT,
                component=Component.FIELD_ANTICIPATOR,
                level="error",
                offer_id=offer_id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return target
        if version is None:
            return target
        document = version.cv_document
        path = self._exported_cv(offer_id, document)
        return with_values(target, document.header, path or "")
