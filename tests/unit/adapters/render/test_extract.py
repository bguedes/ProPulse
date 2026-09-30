"""Text extraction: PDF and DOCX in document order; anything else is DocumentUnreadable."""

import shutil
from pathlib import Path

import docx
import pypdf
import pytest
from docx.oxml import parse_xml

from propulse.adapters.render import extract
from propulse.adapters.render.extract import extract_text
from propulse.ports.errors import DocumentUnreadable
from tests.fixtures.cv.fakes import DOCX_FIXTURE, PDF_FIXTURE


def test_a_docx_yields_paragraphs_then_table_cells_in_order() -> None:
    lines = extract_text(DOCX_FIXTURE).splitlines()

    assert lines[0] == "Alex Example"
    assert lines.index("Summary") < lines.index("Experience") < lines.index("Languages")
    assert lines[-4:] == ["English", "C2", "German", "B2"]


def test_a_pdf_yields_its_text() -> None:
    text = extract_text(PDF_FIXTURE)

    assert text.startswith("Alex Example")
    assert "Designed a retrieval platform serving 40 teams." in text


def test_the_suffix_is_case_insensitive(tmp_path: Path) -> None:
    upper = tmp_path / "CV.PDF"
    shutil.copy(PDF_FIXTURE, upper)

    assert extract_text(upper).startswith("Alex Example")


def test_a_merged_cell_is_read_once(tmp_path: Path) -> None:
    document = docx.Document()
    table = document.add_table(rows=1, cols=3)
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.text = "spans two"
    table.cell(0, 2).text = "alone"
    path = tmp_path / "merged.docx"
    document.save(str(path))

    assert extract_text(path).splitlines() == ["spans two", "alone"]


@pytest.mark.parametrize("name", ["cv.txt", "cv.doc", "cv.rtf", "cv"])
def test_another_suffix_is_unreadable_and_names_the_file_only(tmp_path: Path, name: str) -> None:
    path = tmp_path / "secret-dir" / name
    path.parent.mkdir()
    path.write_text("Alex Example", encoding="utf-8")

    with pytest.raises(DocumentUnreadable) as raised:
        extract_text(path)

    message = str(raised.value)
    assert message.startswith(name)
    assert "secret-dir" not in message
    assert "Alex" not in message


def test_a_corrupt_pdf_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a pdf at all")

    with pytest.raises(DocumentUnreadable, match=r"^cv\.pdf could not be read$"):
        extract_text(path)


def test_a_corrupt_docx_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "cv.docx"
    path.write_bytes(b"PK not really a zip")

    with pytest.raises(DocumentUnreadable, match=r"^cv\.docx could not be read$"):
        extract_text(path)


def test_a_missing_file_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(DocumentUnreadable, match=r"^cv\.docx was not found"):
        extract_text(tmp_path / "cv.docx")


def test_a_file_over_the_limit_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extract, "MAX_BYTES", 100)

    with pytest.raises(DocumentUnreadable, match=r"larger than 10 MB"):
        extract_text(PDF_FIXTURE)


def test_the_limit_is_ten_megabytes() -> None:
    assert extract.MAX_BYTES == 10 * 1024 * 1024


def test_plain_text_is_accepted_only_for_voice_samples(tmp_path: Path) -> None:
    path = tmp_path / "voice.txt"
    path.write_text("I write short, direct sentences.\n", encoding="utf-8")

    assert extract_text(path, plain_text=True) == "I write short, direct sentences.\n"
    with pytest.raises(DocumentUnreadable, match=r"^voice\.txt is not a PDF or DOCX file$"):
        extract_text(path)


def test_the_voice_rejection_names_text_as_accepted(tmp_path: Path) -> None:
    path = tmp_path / "voice.rtf"
    path.write_text("x", encoding="utf-8")

    with pytest.raises(DocumentUnreadable, match=r"^voice\.rtf is not a PDF, DOCX or TXT file$"):
        extract_text(path, plain_text=True)


def test_invalid_utf8_text_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "voice.txt"
    path.write_bytes(b"\xff\xfe\xfa")

    with pytest.raises(DocumentUnreadable, match=r"^voice\.txt is not UTF-8 text: save it as"):
        extract_text(path, plain_text=True)


def test_a_byte_order_mark_is_dropped_from_a_voice_sample(tmp_path: Path) -> None:
    path = tmp_path / "voice.txt"
    path.write_bytes(b"\xef\xbb\xbfShort. Direct.")

    assert extract_text(path, plain_text=True) == "Short. Direct."


def test_docx_hyphen_elements_are_read(tmp_path: Path) -> None:
    document = docx.Document()
    paragraph = document.add_paragraph()
    paragraph._p.append(parse_xml(_HYPHEN_RUN))
    path = tmp_path / "cv.docx"
    document.save(str(path))

    assert extract_text(path) == "long-term architecture"


def test_pdf_extraction_stops_at_the_text_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = pypdf.PdfWriter(clone_from=PDF_FIXTURE)
    writer.add_page(writer.pages[0])
    path = tmp_path / "cv.pdf"
    writer.write(path)
    calls: list[int] = []
    original = pypdf.PageObject.extract_text

    def counting(page: pypdf.PageObject, *args: object, **kwargs: object) -> str:
        calls.append(1)
        return original(page, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pypdf.PageObject, "extract_text", counting)
    monkeypatch.setattr(extract, "MAX_TEXT_CHARS", 10)

    with pytest.raises(DocumentUnreadable, match=r"holds more than 10 characters of text"):
        extract_text(path)

    assert len(calls) == 1


# --------------------------------------------------------------------------- encryption


def _encrypted(tmp_path: Path, user_password: str) -> Path:
    writer = pypdf.PdfWriter(clone_from=PDF_FIXTURE)
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")
    path = tmp_path / "cv.pdf"
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def test_an_owner_password_only_pdf_is_read(tmp_path: Path) -> None:
    path = _encrypted(tmp_path, user_password="")

    assert pypdf.PdfReader(path).is_encrypted
    assert extract_text(path).startswith("Alex Example")


def test_a_user_password_pdf_is_password_protected(tmp_path: Path) -> None:
    path = _encrypted(tmp_path, user_password="secret")

    with pytest.raises(DocumentUnreadable, match=r"^cv\.pdf is password-protected"):
        extract_text(path)


# --------------------------------------------------------------------------- DOCX structure

_NAMESPACES = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:v="urn:schemas-microsoft-com:vml"'
)
_TEXT_BOX_RUN = (
    f"<w:r {_NAMESPACES}><mc:AlternateContent>"
    '<mc:Choice Requires="wps"><w:drawing><wps:txbx><w:txbxContent>'
    "<w:p><w:r><w:t>Inside the box</w:t></w:r></w:p>"
    "</w:txbxContent></wps:txbx></w:drawing></mc:Choice>"
    "<mc:Fallback><w:pict><v:textbox><w:txbxContent>"
    "<w:p><w:r><w:t>Inside the box</w:t></w:r></w:p>"
    "</w:txbxContent></v:textbox></w:pict></mc:Fallback>"
    "</mc:AlternateContent></w:r>"
)
_HYPHEN_RUN = (
    f"<w:r {_NAMESPACES}><w:t>long</w:t><w:noBreakHyphen/>"
    '<w:t xml:space="preserve">term archi</w:t><w:softHyphen/><w:t>tecture</w:t></w:r>'
)
_BLOCK_CONTROL = (
    f"<w:sdt {_NAMESPACES}><w:sdtContent>"
    "<w:p><w:r><w:t>In a content control</w:t></w:r></w:p>"
    "</w:sdtContent></w:sdt>"
)
_INLINE_CONTROL = (
    f"<w:sdt {_NAMESPACES}><w:sdtContent><w:r><w:t> and inline</w:t></w:r></w:sdtContent></w:sdt>"
)


def test_a_docx_yields_headers_text_boxes_content_controls_and_footers(tmp_path: Path) -> None:
    document = docx.Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Header line"
    section.footer.paragraphs[0].text = "Footer line"
    document.add_paragraph("Before the box")
    anchor = document.add_paragraph("Anchor")
    anchor._p.append(parse_xml(_TEXT_BOX_RUN))
    document.add_paragraph("After the box")
    body = document.element.body
    body.insert(len(body) - 1, parse_xml(_BLOCK_CONTROL))  # before the section properties
    inline = document.add_paragraph("Plain")
    inline._p.append(parse_xml(_INLINE_CONTROL))
    path = tmp_path / "cv.docx"
    document.save(str(path))

    assert extract_text(path).splitlines() == [
        "Header line",
        "Before the box",
        "Anchor",
        "Inside the box",
        "After the box",
        "In a content control",
        "Plain and inline",
        "Footer line",
    ]


# --------------------------------------------------------------------------- caps


def test_a_pdf_over_the_page_cap_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "MAX_PDF_PAGES", 0)

    with pytest.raises(DocumentUnreadable, match=r"^alex_example\.pdf has more than 0 pages$"):
        extract_text(PDF_FIXTURE)


def test_a_docx_over_the_uncompressed_cap_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "MAX_DOCX_UNCOMPRESSED_BYTES", 1000)

    with pytest.raises(DocumentUnreadable, match=r"unpacks to more than"):
        extract_text(DOCX_FIXTURE)


def test_text_over_the_length_cap_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "MAX_TEXT_CHARS", 10)

    with pytest.raises(DocumentUnreadable, match=r"holds more than 10 characters of text"):
        extract_text(DOCX_FIXTURE)


def test_the_caps_are_named_constants() -> None:
    assert extract.MAX_PDF_PAGES == 50
    assert extract.MAX_TEXT_CHARS == 200_000
    assert extract.MAX_DOCX_UNCOMPRESSED_BYTES == 64 * 1024 * 1024
