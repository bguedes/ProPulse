"""The inbox: where Bruno drops his CV and voice samples, and what the import may delete.

With ``PROPULSE_CV_SOURCE`` unset, the CV is ``inbox/cv.docx`` or ``inbox/cv.pdf`` in the data
directory. When both exist the import is refused, since the one not imported would stay
behind in plaintext. Voice samples are the ``.txt``, ``.docx`` and ``.pdf`` files of the
``voice`` folder beside the CV, hidden files (``.name``) and Office lock files (``~$name``)
excepted.

A confirmed import deletes only files that resolve inside ``<data_dir>/inbox``; a CV that
``PROPULSE_CV_SOURCE`` points at elsewhere, and its ``voice`` folder, are kept.
"""

import hashlib
from pathlib import Path
from typing import Final

from propulse.adapters.render.extract import MAX_BYTES
from propulse.config.settings import Settings
from propulse.domain.hashing import SHORT_HASH_LENGTH
from propulse.ports.errors import AmbiguousSource, DocumentUnreadable
from propulse.ports.inputs import CvSource

INBOX: Final = "inbox"
CV_NAMES: Final = ("cv.docx", "cv.pdf")
VOICE_DIR: Final = "voice"
VOICE_SUFFIXES: Final = frozenset({".txt", ".docx", ".pdf"})
SKIPPED_PREFIXES: Final = (".", "~$")
AMBIGUOUS: Final = (
    "both inbox/cv.docx and inbox/cv.pdf exist: keep one of them in the inbox, then import again"
)
_CHUNK: Final = 1024 * 1024


def cv_path(settings: Settings) -> Path:
    """``PROPULSE_CV_SOURCE``, a relative value being taken inside the data directory."""
    source = settings.cv_source
    if source.is_absolute() or source.root:
        return source
    return settings.data_dir / source


def cv_candidates(settings: Settings) -> tuple[Path, ...]:
    """Where the CV may be: ``PROPULSE_CV_SOURCE`` when set, else the inbox's DOCX, then PDF."""
    if "cv_source" in settings.model_fields_set:
        return (cv_path(settings),)
    inbox = settings.data_dir / INBOX
    return tuple(inbox / name for name in CV_NAMES)


def resolve_cv_source(settings: Settings) -> Path:
    """The first candidate that exists, or the first candidate when none does."""
    candidates = cv_candidates(settings)
    return next((path for path in candidates if path.is_file()), candidates[0])


class Inbox:
    """Locates, fingerprints and deletes the import's source files."""

    def __init__(self, settings: Settings) -> None:
        """Bind the inbox to the data directory and ``PROPULSE_CV_SOURCE``."""
        self._settings = settings

    def locate(self) -> CvSource:
        """The CV file and the voice samples, in name order.

        Raises:
            AmbiguousSource: ``PROPULSE_CV_SOURCE`` is unset and both CV files exist.
        """
        candidates = cv_candidates(self._settings)
        if len(candidates) > 1 and all(path.is_file() for path in candidates):
            raise AmbiguousSource(AMBIGUOUS)
        cv = resolve_cv_source(self._settings)
        folder = cv.parent / VOICE_DIR
        if not folder.is_dir():
            return CvSource(cv=cv)
        voice = sorted(
            path
            for path in folder.iterdir()
            if path.is_file()
            and path.suffix.lower() in VOICE_SUFFIXES
            and not path.name.startswith(SKIPPED_PREFIXES)
        )
        return CvSource(cv=cv, voice=tuple(voice))

    def digest(self, path: Path) -> str:
        """The short blake2s hash of the file's bytes.

        Raises:
            DocumentUnreadable: The file is larger than the extraction limit.
            OSError: The file cannot be read.
        """
        if path.stat().st_size > MAX_BYTES:
            raise DocumentUnreadable(f"{path.name} is larger than 10 MB")
        hasher = hashlib.blake2s()
        with path.open("rb") as handle:
            while chunk := handle.read(_CHUNK):
                hasher.update(chunk)
        return hasher.hexdigest()[:SHORT_HASH_LENGTH]

    def discard(self, path: Path) -> bool:
        """Delete ``path`` when it resolves inside the inbox.

        Returns:
            ``True`` once deleted, or already gone; ``False`` when it lies outside the inbox
            and was kept.

        Raises:
            OSError: The file is in the inbox but could not be deleted.
        """
        inbox = (self._settings.data_dir / INBOX).resolve()
        if not path.resolve().is_relative_to(inbox):
            return False
        path.unlink(missing_ok=True)
        return True
