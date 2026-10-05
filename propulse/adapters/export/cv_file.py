"""The adapted CV on disk: ``<data_dir>/offers/<offer-id>/v<N>/<Name> - CV.docx`` and ``.pdf``.

Each frozen package version (story 3.10A, AD-28) has its own folder, ``v<N>``, so a file an
earlier paste pointed at is never overwritten by a later version. The file is named after the CV
header's name, so the file an application form receives carries Bruno's name:
:func:`cv_file_name` drops the characters Windows forbids in a file name and control
characters, collapses whitespace and trims trailing dots and spaces; a header without a usable
name gives ``CV.docx``. The ``.pdf`` (story 3.6) takes the same name with its own suffix, side
by side.

:class:`FileExporter` renders a :class:`CvDocument` with the two injected renderers, both from
the same object, and only then writes the version's two files, each atomically: the bytes go to
a temporary file in the version's folder, flushed to disk with mode ``0644``, which then takes
its name, so a reader never sees half a file. Both temporary files are written before either is
renamed, so a render failure or a failed temporary write replaces neither. A current ``.docx``
(the same version written again) is moved aside before the new one takes its name, and put back
if the ``.pdf`` cannot take its own, so the two files never describe different CVs. Any other
CV file in the version's folder (a file under a former header name) is then removed, so the
folder holds one CV in its two forms; a ``.pdf`` counts as a CV file only when it is ``CV.pdf``
or pairs with a CV ``.docx`` of the folder, so a PDF Bruno dropped there is kept. Nothing
outside the version's folder is touched.

:meth:`FileExporter.export` takes an optional ``record``: it is called once both temporary
files are written, with the result and a ``place`` callable that renames them into the version's
folder. The caller records the version in a unit of work that calls ``place`` and commits only
after it succeeded. If ``record`` fails before placing, the temporaries are removed and nothing
is renamed; if it fails after, the placed files are removed, since no record names them. A
version's folder left empty by a failure is removed. ``record`` is for a new version only: when
either of the version's files already exists, :meth:`FileExporter.export` refuses a ``record``
with ``ValueError`` before rendering, since removing placed files would then delete a file an
earlier record named.

:meth:`FileExporter.restore` writes again only the files of a frozen version that are missing,
never replacing one that exists, so the files behind an earlier paste never change.
:meth:`FileExporter.legacy_host_path` finds the unversioned ``offers/<id>/<Name> - CV.docx`` an
export wrote before story 3.10A.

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
from propulse.domain.prefill import CvFormat
from propulse.ports.errors import ExportFailed
from propulse.ports.export import CvExporter, Record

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
VERSION_DIR: Final = "v{n}"
"""A package version's folder under its Offer's: ``v1``, ``v2``, ..."""
TEMP_PREFIX: Final = ".cv-"
TEMP_SUFFIX: Final = ".tmp"
BACKUP_SUFFIX: Final = ".bak"
RECORD_NEEDS_NEW_VERSION: Final = (
    "a record is for a new version only: this version's files already exist"
)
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


def _normal(path: Path) -> Path:
    """``path`` with ``.`` and ``..`` resolved lexically: ``data/../etc`` is not under ``data``."""
    return Path(os.path.normpath(path))


def on_host(settings: Settings, path: Path) -> bool:
    """Whether :func:`host_path` can show ``path`` as a host path."""
    return bool((settings.host_data_dir or "").strip()) and _normal(path).is_relative_to(
        _normal(settings.data_dir)
    )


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
        return _normal(path).as_posix()
    host = (settings.host_data_dir or "").strip()
    separator = "\\" if _WINDOWS_PATH.match(host) else "/"
    parts = _normal(path).relative_to(_normal(settings.data_dir)).parts
    return separator.join([host.rstrip("/\\"), *parts])


class FileExporter:
    """Writes each package version's adapted CV to its two files, the ``.docx`` and the ``.pdf``."""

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

    def folder(self, offer_id: UUID, version: int) -> Path:
        """The folder of the Offer's package version ``version``: ``offers/<id>/v<N>``."""
        return self._settings.data_dir / OFFERS_DIR / str(offer_id) / VERSION_DIR.format(n=version)

    def path(self, offer_id: UUID, version: int, document: CvDocument) -> Path:
        """Where the version's ``.docx`` is written in the container, named after its header."""
        return self.folder(offer_id, version) / cv_file_name(document.header.name)

    def pdf_path(self, offer_id: UUID, version: int, document: CvDocument) -> Path:
        """Where the version's ``.pdf`` is written, beside the ``.docx``."""
        return self.folder(offer_id, version) / pdf_file_name(document.header.name)

    def host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        """The version's ``.docx`` as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.path(offer_id, version, document))

    def pdf_host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        """The version's ``.pdf`` as Bruno sees it on the host; nothing is written."""
        return host_path(self._settings, self.pdf_path(offer_id, version, document))

    def exists(self, offer_id: UUID, version: int, document: CvDocument) -> bool:
        """Whether the version's ``.docx`` is on disk."""
        return self.path(offer_id, version, document).is_file()

    def file_hashes(
        self, offer_id: UUID, version: int, document: CvDocument
    ) -> dict[CvFormat, str | None]:
        """The short hash of each of the version's files as on disk now; ``None`` when unread.

        Story 6.5 uploads a file only when this is still the hash its snapshot recorded.
        """
        found: dict[CvFormat, str | None] = {}
        targets = (
            (CvFormat.DOCX, self.path(offer_id, version, document)),
            (CvFormat.PDF, self.pdf_path(offer_id, version, document)),
        )
        for kind, target in targets:
            try:
                found[kind] = short_hash(target.read_bytes())
            except OSError:
                found[kind] = None
        return found

    def legacy_host_path(self, offer_id: UUID, document: CvDocument) -> str | None:
        """The host path of the unversioned ``.docx`` exported before 3.10A, when it exists."""
        legacy = self._settings.data_dir / OFFERS_DIR / str(offer_id)
        path = legacy / cv_file_name(document.header.name)
        return host_path(self._settings, path) if path.is_file() else None

    def restore(
        self, offer_id: UUID, version: int, document: CvDocument, target_language: TargetLanguage
    ) -> int:
        """Write again the version's files that are missing; an existing one is never replaced.

        Returns:
            How many files were written: 0 when both exist.

        Raises:
            ExportFailed: A rendering or a write failed.
        """
        wanted = (
            (self.path(offer_id, version, document), self._render, RENDER_FAILED),
            (self.pdf_path(offer_id, version, document), self._render_pdf, PDF_RENDER_FAILED),
        )
        missing = [
            (target, render, failure) for target, render, failure in wanted if not target.exists()
        ]
        for target, render, failure in missing:
            data = _rendered(render, document, target_language, failure)
            try:
                temporary = _staged(target, data)
                try:
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
            except OSError as err:
                raise ExportFailed(WRITE_FAILED) from err
        return len(missing)

    def export(
        self,
        offer_id: UUID,
        version: int,
        document: CvDocument,
        target_language: TargetLanguage,
        *,
        record: Record | None = None,
    ) -> ExportResult:
        """Render ``document`` in ``target_language`` and write it as version ``version``.

        Both renderings and both temporary files come first, so neither file is replaced when
        either fails. Any other CV file in the version's folder is removed once both are placed.

        Args:
            offer_id: The Offer.
            version: The package version, whose folder receives the files.
            document: The adapted CV.
            target_language: The language it is written in, for the section labels.
            record: Called once the temporaries are written, with the result and the
                ``place`` callable that renames them; without it they are placed at once.

        Raises:
            ValueError: A ``record`` was given for a version whose files already exist.
            ExportFailed: A rendering or a write failed.
            Exception: Whatever ``record`` raised; the temporaries, or the placed files, are
                removed first.
        """
        target = self.path(offer_id, version, document)
        pdf_target = self.pdf_path(offer_id, version, document)
        if record is not None and (target.exists() or pdf_target.exists()):
            raise ValueError(RECORD_NEEDS_NEW_VERSION)
        data = _rendered(self._render, document, target_language, RENDER_FAILED)
        pdf = _rendered(self._render_pdf, document, target_language, PDF_RENDER_FAILED)
        result = ExportResult(
            host_path=self.host_path(offer_id, version, document),
            file_hash=short_hash(data),
            pdf_host_path=self.pdf_host_path(offer_id, version, document),
            pdf_file_hash=short_hash(pdf),
        )
        created = not target.parent.exists()
        pair = _Pair(first=(target, data), second=(pdf_target, pdf))
        try:
            pair.stage()
            if record is None:
                pair.place()
            else:
                record(result, pair.place)
        except OSError as err:
            pair.abandon(created, unrecorded=record is not None)
            raise ExportFailed(WRITE_FAILED) from err
        except BaseException:
            pair.abandon(created, unrecorded=record is not None)
            raise
        pair.release()
        return result


class _Pair:
    """The two files of one version: staged beside their targets, then placed together."""

    def __init__(self, first: tuple[Path, bytes], second: tuple[Path, bytes]) -> None:
        self._first = first
        self._second = second
        self._staged: list[Path] = []
        self._placed = False

    def stage(self) -> None:
        """Write both files' bytes to temporaries in the targets' folder."""
        for target, data in (self._first, self._second):
            self._staged.append(_staged(target, data))

    def place(self) -> None:
        """Rename both temporaries over their targets, then remove the folder's other CVs.

        Raises:
            ExportFailed: A rename failed; the first target is back as it was.
        """
        first, second = self._first[0], self._second[0]
        try:
            _swap_pair((self._staged[0], first), (self._staged[1], second))
            self._placed = True
            for directory in dict.fromkeys((first.parent, second.parent)):
                _fsync_directory(directory)
            _remove_other_cv_files(first, second)
        except OSError as err:
            raise ExportFailed(WRITE_FAILED) from err

    def release(self) -> None:
        """Remove any temporary left behind."""
        for temporary in self._staged:
            temporary.unlink(missing_ok=True)

    def abandon(self, created: bool, *, unrecorded: bool) -> None:
        """After a failure: remove the temporaries, and a new folder left empty.

        With ``unrecorded``, files already placed are removed too: the record that would have
        named them failed. This is safe only because a ``record`` is refused for a version whose
        files already exist (:meth:`FileExporter.export`): the placed files are new.
        """
        self.release()
        folder = self._first[0].parent
        try:
            if self._placed and unrecorded:
                self._first[0].unlink(missing_ok=True)
                self._second[0].unlink(missing_ok=True)
            if created and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:  # the failure being raised matters more than this cleanup
            return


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
