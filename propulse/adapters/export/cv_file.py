"""The adapted CV on disk: ``<data_dir>/offers/<offer-id>/<Name> - CV.docx`` and ``.pdf`` (AD-15).

The file is named after the CV header's name, so the file an application form receives carries
Bruno's name: :func:`cv_file_name` drops the characters Windows forbids in a file name and
control characters, collapses whitespace and trims trailing dots and spaces; a header without a
usable name gives ``CV.docx``. The ``.pdf`` (story 3.6) takes the same name with its own
suffix, side by side.

:class:`FileExporter` renders a :class:`CvDocument` with the two injected renderers, both from
the same object, and only then replaces the Offer's two files, each atomically: the bytes go to
a temporary file beside it, flushed to disk with mode ``0644``, which then takes its name, so a
reader never sees half a file. Both temporary files are written before either is renamed, so a
render failure or a failed temporary write replaces neither. The current ``.docx`` is moved
aside before the new one takes its name, and put back if the ``.pdf`` cannot take its own, so
the two files never describe different CVs. Any other CV file in the Offer's folder (the
``cv.docx`` of earlier exports, or a file under a former header name) is then removed, so the
folder holds one CV in its two forms; a ``.pdf`` counts as a CV file only when it is ``CV.pdf``
or pairs with a CV ``.docx`` of the folder, so a PDF Bruno dropped there is kept. Versioned
files arrive with story 3.10.

:func:`host_path` is the one place a container path becomes a host path.
"""

import os
import re
import tempfile
import uuid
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
DOCX_EXTENSION: Final = ".docx"
PDF_EXTENSION: Final = ".pdf"
CV_FILE_SUFFIX: Final = " - CV.docx"
PDF_FILE_SUFFIX: Final = " - CV.pdf"
FALLBACK_FILE_NAME: Final = "CV.docx"
FALLBACK_PDF_NAME: Final = "CV.pdf"
LEGACY_FILE_NAME: Final = "cv.docx"
MAX_NAME_CHARS: Final = 100
FILE_MODE: Final = 0o644
TEMP_PREFIX: Final = ".cv-"
TEMP_SUFFIX: Final = ".tmp"
BACKUP_SUFFIX: Final = ".bak"
RENDER_FAILED: Final = "the adapted CV could not be rendered to .docx: check the app's output"
PDF_RENDER_FAILED: Final = "the adapted CV could not be rendered to .pdf: check the app's output"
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


def pdf_file_name(name: str) -> str:
    """The ``.pdf`` beside :func:`cv_file_name`'s file: ``<Name> - CV.pdf``, or ``CV.pdf``."""
    return cv_file_name(name).removesuffix(DOCX_EXTENSION) + PDF_EXTENSION


def _is_cv_docx(name: str) -> bool:
    """Whether ``name`` is a CV ``.docx`` this exporter writes or wrote, under any header name."""
    folded = name.casefold()
    return folded == LEGACY_FILE_NAME or folded.endswith(CV_FILE_SUFFIX.casefold())


def _is_cv_pdf(name: str, docx_stems: set[str]) -> bool:
    """Whether ``name`` is ``CV.pdf`` or the ``.pdf`` of a CV ``.docx`` whose stem is listed."""
    folded = name.casefold()
    if folded == FALLBACK_PDF_NAME.casefold():
        return True
    return folded.endswith(PDF_FILE_SUFFIX.casefold()) and (
        folded.removesuffix(PDF_EXTENSION) in docx_stems
    )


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
    """Writes each Offer's adapted CV to its two files, the ``.docx`` and the ``.pdf``."""

    def __init__(self, settings: Settings, render: Renderer, render_pdf: Renderer) -> None:
        """Bind the exporter.

        Args:
            settings: The settings, for the data directory and the host data directory.
            render: Renders a CV, in its language, to the bytes of a ``.docx`` file.
            render_pdf: Renders a CV, in its language, to the bytes of a ``.pdf`` file.
        """
        self._settings = settings
        self._render = render
        self._render_pdf = render_pdf

    def _folder(self, offer_id: UUID) -> Path:
        return self._settings.data_dir / OFFERS_DIR / str(offer_id)

    def path(self, offer_id: UUID, document: CvDocument) -> Path:
        """Where the Offer's ``.docx`` is written, inside the container, named after its header."""
        return self._folder(offer_id) / cv_file_name(document.header.name)

    def pdf_path(self, offer_id: UUID, document: CvDocument) -> Path:
        """Where the Offer's ``.pdf`` is written, beside the ``.docx``."""
        return self._folder(offer_id) / pdf_file_name(document.header.name)

    def host_path(self, offer_id: UUID, document: CvDocument) -> str:
        """The Offer's ``.docx`` as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.path(offer_id, document))

    def pdf_host_path(self, offer_id: UUID, document: CvDocument) -> str:
        """The Offer's ``.pdf`` as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.pdf_path(offer_id, document))

    def export(
        self, offer_id: UUID, document: CvDocument, target_language: TargetLanguage
    ) -> ExportResult:
        """Render ``document`` in ``target_language`` and replace the Offer's two files with it.

        Both renderings and both temporary files come first, so neither file is replaced when
        either fails. Any other CV file in the Offer's folder is removed afterwards.

        Raises:
            ExportFailed: A rendering or a write failed.
        """
        data = _rendered(self._render, document, target_language, RENDER_FAILED)
        pdf = _rendered(self._render_pdf, document, target_language, PDF_RENDER_FAILED)
        target = self.path(offer_id, document)
        pdf_target = self.pdf_path(offer_id, document)
        try:
            _replace_pair((target, data), (pdf_target, pdf))
            _remove_other_cv_files(target, pdf_target)
        except OSError as err:
            raise ExportFailed(WRITE_FAILED) from err
        return ExportResult(
            host_path=self.host_path(offer_id, document),
            file_hash=short_hash(data),
            pdf_host_path=self.pdf_host_path(offer_id, document),
            pdf_file_hash=short_hash(pdf),
        )


def _rendered(
    render: Renderer, document: CvDocument, target_language: TargetLanguage, failure: str
) -> bytes:
    """``render``'s bytes for ``document``; any failure is :class:`ExportFailed` naming no text."""
    try:
        return render(document, target_language)
    except Exception as err:  # the renderer's message could carry CV text
        raise ExportFailed(failure) from err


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


def _staged(target: Path, data: bytes) -> Path:
    """Write ``data`` to a temporary file beside ``target``, flushed to disk with mode 0644."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=TEMP_SUFFIX, dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, FILE_MODE)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return Path(temporary)


def _swap_pair(first: tuple[Path, Path], second: tuple[Path, Path]) -> None:
    """Rename each staged file over its target; the first target comes back if either fails.

    Each pair is ``(temporary, target)``. The first target, when it exists, is moved aside to a
    backup first, restored when a rename fails (or the new file removed when there was none),
    and deleted once both renames succeeded.
    """
    (first_temporary, first_target), (second_temporary, second_target) = first, second
    backup: Path | None = None
    if first_target.exists():
        backup = first_target.with_name(f"{TEMP_PREFIX}{uuid.uuid4().hex}{BACKUP_SUFFIX}")
        os.replace(first_target, backup)
    try:
        os.replace(first_temporary, first_target)
        os.replace(second_temporary, second_target)
    except BaseException:
        if backup is None:
            first_target.unlink(missing_ok=True)
        else:
            os.replace(backup, first_target)
        raise
    if backup is not None:
        backup.unlink(missing_ok=True)


def _replace_pair(first: tuple[Path, bytes], second: tuple[Path, bytes]) -> None:
    """Stage both files' bytes beside their targets, then rename both over their targets.

    A failure leaves no temporary file behind and replaces neither target: while staging,
    nothing was renamed; while renaming, the first target is restored (:func:`_swap_pair`).
    """
    staged: list[Path] = []
    try:
        for target, data in (first, second):
            staged.append(_staged(target, data))
        _swap_pair((staged[0], first[0]), (staged[1], second[0]))
    finally:
        for temporary in staged:
            temporary.unlink(missing_ok=True)
    for directory in dict.fromkeys((first[0].parent, second[0].parent)):
        _fsync_directory(directory)


def _remove_other_cv_files(*targets: Path) -> None:
    """Remove every CV file beside ``targets`` but the targets themselves, compared case-blind.

    A ``.pdf`` is removed only when it is ``CV.pdf`` or its stem is that of a CV ``.docx`` in
    the folder, current or removed here. Case-blind, because on Windows and macOS ``CV.docx``
    and ``cv.docx`` are one file.
    """
    folder = targets[0].parent
    kept = {target.name.casefold() for target in targets}
    names = [sibling.name for sibling in folder.iterdir() if sibling.is_file()]
    docx_stems = {Path(name).stem.casefold() for name in names if _is_cv_docx(name)}
    for name in names:
        removable = _is_cv_docx(name) or _is_cv_pdf(name, docx_stems)
        if name.casefold() not in kept and removable:
            (folder / name).unlink(missing_ok=True)


# mypy --strict checks here that the exporter satisfies the port.
_EXPORT_PORT: Final[type[CvExporter]] = FileExporter
