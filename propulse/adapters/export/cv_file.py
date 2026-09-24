"""The adapted CV on disk: ``<data_dir>/offers/<offer-id>/cv.docx`` (story 3.1, AD-15).

:class:`FileExporter` renders a :class:`CvDocument` with the injected renderer and replaces the
Offer's file atomically: the bytes go to a temporary file beside it, which then takes its name,
so a reader never sees half a file. Versioned files arrive with story 3.10.

:func:`host_path` is the one place a container path becomes a host path.
"""

import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Final
from uuid import UUID

from propulse.config.settings import Settings
from propulse.domain.cv import CvDocument
from propulse.domain.export import ExportResult
from propulse.domain.hashing import short_hash
from propulse.domain.offers import TargetLanguage
from propulse.ports.errors import ExportFailed
from propulse.ports.export import CvExporter

OFFERS_DIR: Final = "offers"
CV_FILE_NAME: Final = "cv.docx"
TEMP_PREFIX: Final = ".cv-"
TEMP_SUFFIX: Final = ".tmp"
RENDER_FAILED: Final = "the adapted CV could not be rendered to .docx: check the app's output"
WRITE_FAILED: Final = (
    "the adapted CV could not be written under the data directory: check that it is writable"
)
_WINDOWS_PATH: Final = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")

type Renderer = Callable[[CvDocument, TargetLanguage], bytes]


def on_host(settings: Settings, path: Path) -> bool:
    """Whether :func:`host_path` can show ``path`` as a host path."""
    return bool((settings.host_data_dir or "").strip()) and path.is_relative_to(settings.data_dir)


def host_path(settings: Settings, path: Path) -> str:
    """Show ``path`` as Bruno sees it on the host, when it lies under the data directory.

    Args:
        settings: The settings, for the data directory and ``PROPULSE_HOST_DATA_DIR``.
        path: A path inside the container.

    Returns:
        The host path, joined with the host's own separator (a backslash for a drive letter or
        a UNC prefix, ``/`` otherwise); ``path`` itself, in POSIX form, when it lies outside
        the data directory or the host data directory is unknown.
    """
    if not on_host(settings, path):
        return path.as_posix()
    host = (settings.host_data_dir or "").strip()
    separator = "\\" if _WINDOWS_PATH.match(host) else "/"
    parts = path.relative_to(settings.data_dir).parts
    return separator.join([host.rstrip("/\\"), *parts])


class FileExporter:
    """Writes each Offer's adapted CV to its one file."""

    def __init__(self, settings: Settings, render: Renderer) -> None:
        """Bind the exporter.

        Args:
            settings: The settings, for the data directory and the host data directory.
            render: Renders a CV, in its language, to the bytes of a ``.docx`` file.
        """
        self._settings = settings
        self._render = render

    def path(self, offer_id: UUID) -> Path:
        """Where the Offer's CV is written, inside the container."""
        return self._settings.data_dir / OFFERS_DIR / str(offer_id) / CV_FILE_NAME

    def host_path(self, offer_id: UUID) -> str:
        """The Offer's file as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.path(offer_id))

    def export(
        self, offer_id: UUID, document: CvDocument, target_language: TargetLanguage
    ) -> ExportResult:
        """Render ``document`` in ``target_language`` and replace the Offer's file with it.

        Raises:
            ExportFailed: The rendering or the write failed; nothing was replaced.
        """
        try:
            data = self._render(document, target_language)
        except Exception as err:  # the renderer's message could carry CV text
            raise ExportFailed(RENDER_FAILED) from err
        target = self.path(offer_id)
        try:
            _replace(target, data)
        except OSError as err:
            raise ExportFailed(WRITE_FAILED) from err
        return ExportResult(host_path=self.host_path(offer_id), file_hash=short_hash(data))


def _replace(target: Path, data: bytes) -> None:
    """Write ``data`` beside ``target``, then rename it over ``target``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=TEMP_SUFFIX, dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# mypy --strict checks here that the exporter satisfies the port.
_EXPORT_PORT: Final[type[CvExporter]] = FileExporter
