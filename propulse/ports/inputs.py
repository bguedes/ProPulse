"""The inputs ports: the versioned store of imported CVs, and the text extractor.

:class:`InputsRepository` persists :class:`InputVersion` rows append-only, and the ``required``
flags Bruno sets on claims, keyed by fingerprint so they carry across versions (AD-23).
:class:`TextExtractor` turns a source document into plain text.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from propulse.domain.inputs import AddOutcome, InputVersion, NewInputVersion

VOICE_LABEL: Final = "voice"


@dataclass(frozen=True)
class CvSource:
    """Where an import reads from.

    Attributes:
        cv: The master CV file.
        voice: The voice sample files, in name order.
        voice_folder: Whether the voice folder exists: an empty one drops the current
            version's samples, an absent one carries them forward.
    """

    cv: Path
    voice: tuple[Path, ...] = ()
    voice_folder: bool = False

    def files(self) -> tuple[Path, ...]:
        """Every file the import reads."""
        return (self.cv, *self.voice)

    def label(self, path: Path) -> str:
        """How a result names ``path``: its name, or ``voice/<name>`` for a voice sample."""
        return path.name if path == self.cv else f"{VOICE_LABEL}/{path.name}"


class InputsRepository(Protocol):
    """Append-only versions of the imported inputs, plus the claims' ``required`` flags."""

    def add_version(self, new: NewInputVersion) -> AddOutcome:
        """Add ``new`` as the next version, unless its source hash equals the current one's.

        Args:
            new: The confirmed import.

        Returns:
            The version now current, and whether it was created.

        Raises:
            StoreError: The version could not be written; nothing was.
        """
        ...

    def current(self) -> InputVersion | None:
        """The latest version, or ``None`` before the first import.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def get(self, version: int) -> InputVersion | None:
        """Version ``version``, or ``None`` when there is no such version.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def set_required(self, fingerprint: str, required: bool) -> None:
        """Set the ``required`` flag of the claim with ``fingerprint``.

        Raises:
            StoreError: The flag could not be written.
        """
        ...

    def requirements(self) -> dict[str, bool]:
        """Every flag set so far, by fingerprint.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class TextExtractor(Protocol):
    """Reads a document's plain text."""

    def __call__(self, path: Path, *, plain_text: bool = False) -> str:
        """Extract the text of ``path``.

        Args:
            path: A ``.pdf`` or ``.docx`` file; a ``.txt`` file too with ``plain_text``.
            plain_text: Also accept ``.txt``, read as UTF-8; for voice samples.

        Returns:
            The text, paragraphs separated by newlines.

        Raises:
            DocumentUnreadable: Another suffix, a file over the size limit, or a failed
                extraction; the message names the file name only.
        """
        ...
