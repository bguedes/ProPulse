"""Plain text out of a source document: pypdf for ``.pdf``, python-docx for ``.docx``.

The CV import reads Bruno's master CV and his voice samples through :func:`extract_text`.
Nothing is copied or written anywhere; the text lives in memory only. Every failure is a
:class:`DocumentUnreadable` whose message names the file name only, never a directory and
never the content.
"""

import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import docx
import pypdf
from docx.document import Document as DocxDocument

from propulse.ports.errors import DocumentUnreadable
from propulse.ports.inputs import TextExtractor

MAX_BYTES: Final = 10 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED_BYTES: Final = 64 * 1024 * 1024
"""A DOCX is a zip: its members' total uncompressed size is capped, against zip bombs."""
MAX_PDF_PAGES: Final = 50
MAX_TEXT_CHARS: Final = 200_000
PDF: Final = ".pdf"
DOCX: Final = ".docx"
TXT: Final = ".txt"
DOCUMENT_SUFFIXES: Final = frozenset({PDF, DOCX})
_W: Final = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PARAGRAPH: Final = f"{_W}p"
_TEXT_TAGS: Final = {
    f"{_W}t": None,
    f"{_W}tab": "\t",
    f"{_W}br": "\n",
    f"{_W}cr": "\n",
    f"{_W}noBreakHyphen": "-",
    f"{_W}softHyphen": "",
}
_FALLBACK: Final = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _unreadable(path: Path, why: str) -> DocumentUnreadable:
    return DocumentUnreadable(f"{path.name} {why}")


def extract_text(path: Path, *, plain_text: bool = False) -> str:
    """Extract the text of ``path``, paragraphs separated by newlines.

    Args:
        path: A ``.pdf`` or ``.docx`` file (case-insensitive suffix).
        plain_text: Also accept ``.txt``, read as UTF-8 (a byte-order mark is dropped); for
            voice samples.

    Returns:
        The text: the pages of a PDF in order; for a DOCX, the section headers, then every
        paragraph of the body in document order (table cells, text boxes and content controls
        included), then the footers.

    Raises:
        DocumentUnreadable: Another suffix, a missing file, a file over 10 MB, a DOCX over
            its uncompressed cap, a PDF over its page cap, text over its length cap, a PDF
            that needs a password, or a failed extraction. The message names the file name
            only.
    """
    suffix = path.suffix.lower()
    allowed = DOCUMENT_SUFFIXES | {TXT} if plain_text else DOCUMENT_SUFFIXES
    if suffix not in allowed:
        kinds = "a PDF, DOCX or TXT file" if plain_text else "a PDF or DOCX file"
        raise _unreadable(path, f"is not {kinds}")
    try:
        size = path.stat().st_size
    except OSError as err:
        raise _unreadable(path, "was not found or cannot be read") from err
    if size > MAX_BYTES:
        raise _unreadable(path, "is larger than 10 MB")
    try:
        if suffix == PDF:
            text = _pdf_text(path)
        elif suffix == DOCX:
            text = _docx_text(path)
        else:
            text = path.read_text(encoding="utf-8-sig")
    except DocumentUnreadable:
        raise
    except UnicodeDecodeError as err:
        raise _unreadable(path, "is not UTF-8 text: save it as UTF-8, then import again") from err
    except Exception as err:  # a corrupt file raises almost anything from either parser
        raise _unreadable(path, "could not be read") from err
    if len(text) > MAX_TEXT_CHARS:
        raise _too_long(path)
    return text


def _too_long(path: Path) -> DocumentUnreadable:
    return _unreadable(path, f"holds more than {MAX_TEXT_CHARS} characters of text")


def _pdf_text(path: Path) -> str:
    reader = pypdf.PdfReader(path)
    if reader.is_encrypted:
        try:  # an owner password alone restricts editing, not reading: the empty user password
            opened = reader.decrypt("")
        except Exception as err:  # an encryption pypdf cannot handle
            raise _unreadable(path, "is encrypted in a way ProPulse cannot open") from err
        if opened == pypdf.PasswordType.NOT_DECRYPTED:
            raise _unreadable(path, "is password-protected: save a copy without a password")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise _unreadable(path, f"has more than {MAX_PDF_PAGES} pages")
    pages: list[str] = []
    length = -1  # the joined length: each page and its newline separator, less the last one
    for page in reader.pages:  # stop at the text cap, not after every page
        text = page.extract_text() or ""
        length += len(text) + 1
        if length > MAX_TEXT_CHARS:
            raise _too_long(path)
        pages.append(text)
    return "\n".join(pages)


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        if sum(member.file_size for member in archive.infolist()) > MAX_DOCX_UNCOMPRESSED_BYTES:
            raise _unreadable(path, "unpacks to more than 64 MB")
    document = docx.Document(str(path))
    roots = [*_parts(document, footer=False), document.element.body, *_parts(document, footer=True)]
    return "\n".join(text for root in roots for text in _paragraphs(root))


def _parts(document: DocxDocument, *, footer: bool) -> list[Any]:
    """The distinct header (or footer) parts' root elements, in section order."""
    roots: list[Any] = []
    for section in document.sections:
        items = (
            (section.first_page_footer, section.footer, section.even_page_footer)
            if footer
            else (section.first_page_header, section.header, section.even_page_header)
        )
        for item in items:
            if item.is_linked_to_previous:  # no definition of its own: nothing to read
                continue
            root = item.part.element
            if not any(root is other for other in roots):
                roots.append(root)
    return roots


def _paragraphs(root: Any) -> Iterator[str]:  # noqa: ANN401 - lxml elements are untyped
    """Every paragraph under ``root``, in document order, skipping compatibility fallbacks.

    A text box's paragraphs follow the paragraph that anchors it; a content control's are
    read in place. ``mc:Fallback`` repeats a text box for old readers, so it is skipped.
    """
    for paragraph in root.iter(_PARAGRAPH):
        if not _inside_fallback(paragraph, stop=root):
            yield _paragraph_text(paragraph)


def _paragraph_text(paragraph: Any) -> str:  # noqa: ANN401 - lxml elements are untyped
    """The paragraph's own text: runs, hyperlinks and inline content controls, not nested ones."""
    parts: list[str] = []
    for node in paragraph.iter(*_TEXT_TAGS):
        if _owner(node) is not paragraph or _inside_fallback(node, stop=paragraph):
            continue
        replacement = _TEXT_TAGS[node.tag]
        parts.append(node.text or "" if replacement is None else replacement)
    return "".join(parts)


def _owner(node: Any) -> Any:  # noqa: ANN401 - lxml elements are untyped
    """The nearest enclosing paragraph."""
    parent = node.getparent()
    while parent is not None and parent.tag != _PARAGRAPH:
        parent = parent.getparent()
    return parent


def _inside_fallback(node: Any, *, stop: Any) -> bool:  # noqa: ANN401 - lxml is untyped
    parent = node.getparent()
    while parent is not None and parent is not stop:
        if parent.tag == _FALLBACK:
            return True
        parent = parent.getparent()
    return False


# mypy --strict checks here that the function satisfies the port.
_EXTRACTOR: Final[TextExtractor] = extract_text
