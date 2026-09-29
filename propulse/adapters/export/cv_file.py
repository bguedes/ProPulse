"""The adapted CV on disk: ``<data_dir>/offers/<offer-id>/<Name> - CV.docx`` (story 3.1, AD-15).

The file is named after the CV header's name, so the file an application form receives carries
Bruno's name: :func:`cv_file_name` drops the characters Windows forbids in a file name and
control characters, collapses whitespace and trims trailing dots and spaces; a header without a
usable name gives ``CV.docx``.

:class:`FileExporter` renders a :class:`CvDocument` with the injected renderer and replaces the
Offer's file atomically: the bytes go to a temporary file beside it, flushed to disk with mode
``0644``, which then takes its name, so a reader never sees half a file. Any other CV file in
the Offer's folder (the ``cv.docx`` of earlier exports, or a file under a former header name)
is then removed, so the folder holds one CV. Versioned files arrive with story 3.10.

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
CV_FILE_SUFFIX: Final = " - CV.docx"
FALLBACK_FILE_NAME: Final = "CV.docx"
LEGACY_FILE_NAME: Final = "cv.docx"
MAX_NAME_CHARS: Final = 100
FILE_MODE: Final = 0o644
TEMP_PREFIX: Final = ".cv-"
TEMP_SUFFIX: Final = ".tmp"
RENDER_FAILED: Final = "the adapted CV could not be rendered to .docx: check the app's output"
WRITE_FAILED: Final = (
    "the adapted CV could not be written under the data directory: check that it is writable"
)
_WINDOWS_PATH: Final = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_FORBIDDEN_IN_NAME: Final = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE: Final = re.compile(r"\s+")
_TRAILING_IN_NAME: Final = ". "

type Renderer = Callable[[CvDocument, TargetLanguage], bytes]


def cv_file_name(name: str) -> str:
    r"""The file name of a CV whose header names ``name``: ``<Name> - CV.docx``.

    Windows-forbidden characters (``<>:"/\|?*``) and control characters are dropped,
    whitespace is collapsed to single spaces, the name is cut to :data:`MAX_NAME_CHARS`
    characters and its trailing dots and spaces are trimmed.

    Returns:
        ``<Name> - CV.docx``, or ``CV.docx`` when nothing of the name is left.
    """
    spaced = _FORBIDDEN_IN_NAME.sub("", _WHITESPACE.sub(" ", name))
    cleaned = _WHITESPACE.sub(" ", spaced).strip()
    cleaned = cleaned[:MAX_NAME_CHARS].rstrip(_TRAILING_IN_NAME)
    return cleaned + CV_FILE_SUFFIX if cleaned else FALLBACK_FILE_NAME


def _is_cv_file(name: str) -> bool:
    """Whether ``name`` is a CV file this exporter writes or wrote, under any header name."""
    folded = name.casefold()
    return folded == LEGACY_FILE_NAME or folded.endswith(CV_FILE_SUFFIX.casefold())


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

    def path(self, offer_id: UUID, document: CvDocument) -> Path:
        """Where the Offer's CV is written, inside the container, named after its header."""
        folder = self._settings.data_dir / OFFERS_DIR / str(offer_id)
        return folder / cv_file_name(document.header.name)

    def host_path(self, offer_id: UUID, document: CvDocument) -> str:
        """The Offer's file as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.path(offer_id, document))

    def export(
        self, offer_id: UUID, document: CvDocument, target_language: TargetLanguage
    ) -> ExportResult:
        """Render ``document`` in ``target_language`` and replace the Offer's file with it.

        Any other CV file in the Offer's folder is removed afterwards.

        Raises:
            ExportFailed: The rendering or the write failed; nothing was replaced.
        """
        try:
            data = self._render(document, target_language)
        except Exception as err:  # the renderer's message could carry CV text
            raise ExportFailed(RENDER_FAILED) from err
        target = self.path(offer_id, document)
        try:
            _replace(target, data)
            _remove_other_cv_files(target)
        except OSError as err:
            raise ExportFailed(WRITE_FAILED) from err
        return ExportResult(
            host_path=self.host_path(offer_id, document), file_hash=short_hash(data)
        )


def _fsync_directory(directory: Path) -> None:
    """Flush ``directory``'s entries to disk where a directory can be opened.

    Windows cannot open a directory for ``fsync``; there the rename is left to NTFS's journal.
    """
    if os.name == "nt":
        return
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _replace(target: Path, data: bytes) -> None:
    """Write ``data`` beside ``target``, flushed to disk with mode 0644, then rename it over."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=TEMP_SUFFIX, dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, FILE_MODE)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    _fsync_directory(target.parent)


def _remove_other_cv_files(target: Path) -> None:
    """Remove every CV file beside ``target`` but ``target`` itself, compared case-blind.

    Case-blind, because on Windows and macOS ``CV.docx`` and ``cv.docx`` are one file.
    """
    for sibling in target.parent.iterdir():
        itself = sibling.name.casefold() == target.name.casefold()
        if not itself and _is_cv_file(sibling.name) and sibling.is_file():
            sibling.unlink(missing_ok=True)


# mypy --strict checks here that the exporter satisfies the port.
_EXPORT_PORT: Final[type[CvExporter]] = FileExporter
