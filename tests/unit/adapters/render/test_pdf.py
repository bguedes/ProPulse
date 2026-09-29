"""The ``.pdf`` renderer: the same CV as the ``.docx``, read back with pypdf."""

import io
import time

import docx
import pypdf
import pytest

from propulse.adapters.render.docx import render_docx
from propulse.adapters.render.labels import LABELS
from propulse.adapters.render.pdf import render_pdf, winansi
from propulse.domain.cv import CvDocument, CvHeader, ExperienceEntry
from propulse.domain.hashing import short_hash
from propulse.domain.offers import TargetLanguage
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.persona import faithful_document

SECTIONS = ("summary", "experience", "education", "certifications", "languages")
STANDARD_FONTS = {"/Helvetica", "/Helvetica-Bold"}


def _reader(data: bytes) -> pypdf.PdfReader:
    return pypdf.PdfReader(io.BytesIO(data))


def _text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in _reader(data).pages)


def _lines(data: bytes) -> list[str]:
    return [line.strip() for line in _text(data).splitlines() if line.strip()]


def test_the_pdf_is_a_pdf_of_real_text() -> None:
    data = render_pdf(faithful_document())

    assert data.startswith(b"%PDF-")
    reader = _reader(data)
    assert len(reader.pages) >= 1
    assert _text(data).strip()
    assert "/Image" not in {
        str(value.get("/Subtype"))
        for page in reader.pages
        for value in (page.get("/Resources", {}).get("/XObject") or {}).values()
    }


@pytest.mark.parametrize("language", ["en", "fr"])
def test_every_label_the_name_and_each_bullet_are_extracted(language: TargetLanguage) -> None:
    cv = faithful_document()

    text = _text(render_pdf(cv, language))

    assert cv.header.name in text
    labels = LABELS[language]
    for section in SECTIONS:
        assert labels[section] in text
    for entry in cv.experience:
        for bullet in entry.bullets:
            assert bullet in text


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_headings_follow_the_docx_order_and_labels(language: TargetLanguage) -> None:
    cv = faithful_document()
    labels = LABELS[language]
    headings = {labels[section] for section in SECTIONS}
    docx_texts = [
        paragraph.text
        for paragraph in docx.Document(io.BytesIO(render_docx(cv, language))).paragraphs
    ]

    pdf_lines = _lines(render_pdf(cv, language))

    assert [line for line in pdf_lines if line in headings] == [
        text for text in docx_texts if text in headings
    ]
    assert f"{labels['technologies']}Python, Kubernetes, PostgreSQL" in pdf_lines
    assert "Lead Data Architect, Example Corp" in pdf_lines
    assert "English — C2" in pdf_lines


def test_the_same_cv_gives_the_same_bytes_at_any_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    monkeypatch.setattr(time, "time", lambda: 1_700_000_000.0)
    earlier = render_pdf(adapted_document(), "fr")
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000.0)

    later = render_pdf(adapted_document(), "fr")

    assert short_hash(earlier) == short_hash(later)
    assert earlier == later


def test_every_font_is_a_standard_helvetica_and_none_is_embedded() -> None:
    reader = _reader(render_pdf(faithful_document(), "fr"))

    fonts = [
        font.get_object()
        for page in reader.pages
        for font in page["/Resources"]["/Font"].get_object().values()
    ]
    assert fonts
    for font in fonts:
        assert font["/Subtype"] == "/Type1"
        assert font["/BaseFont"] in STANDARD_FONTS
        descriptor = font.get("/FontDescriptor")
        keys = set(descriptor.get_object()) if descriptor is not None else set()
        assert not {"/FontFile", "/FontFile2", "/FontFile3"} & keys


def test_a_different_cv_gives_different_bytes() -> None:
    assert render_pdf(faithful_document()) != render_pdf(adapted_document())


@pytest.mark.parametrize(("language", "tag"), [("en", "en-GB"), ("fr", "fr-FR")])
def test_the_metadata_is_the_cvs_own(language: TargetLanguage, tag: str) -> None:
    reader = _reader(render_pdf(faithful_document(), language))

    metadata = reader.metadata
    assert metadata is not None
    assert metadata.author == "Alex Example"
    assert metadata.title == "Alex Example — CV"
    assert reader.trailer["/Root"]["/Lang"] == tag


def test_a_nameless_cv_is_titled_cv() -> None:
    metadata = _reader(render_pdf(CvDocument(header=CvHeader(name=" ")))).metadata

    assert metadata is not None
    assert metadata.title == "CV"


def test_a_french_cv_is_drawn_as_is() -> None:
    cv = faithful_document().model_copy(
        update={"summary": ("Architecte à l'œuvre depuis 2014, budget 5 € — sans détour.",)}
    )

    text = _text(render_pdf(cv, "fr"))

    assert "Architecte à l'œuvre depuis 2014, budget 5 € — sans détour." in text
    assert "Profil" in text
    assert "Expérience" in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Café œuvre € —", "Café œuvre € —"),
        ("a → b ✓", "a ? b ?"),
        ("中文", "??"),
        ("Dő ﬁn", "Do fin"),
        ("Łukasz", "?ukasz"),
        ("tab\tkept", "tab\tkept"),
        ("zero\u200bwidth\u200d join\u00adsoft\ufeff", "zerowidth joinsoft"),
        ("pre\u2010fix non\u2011breaking 5 \u2212 3", "pre-fix non-breaking 5 - 3"),
        ("del\x7fgone", "del?gone"),
    ],
)
def test_an_unencodable_character_is_replaced(text: str, expected: str) -> None:
    assert winansi(text) == expected


def test_an_unencodable_character_does_not_fail_the_render() -> None:
    cv = faithful_document().model_copy(update={"summary": ("Built a → pipeline ✓ 中文 Dő.",)})

    text = _text(render_pdf(cv))

    assert "Built a ? pipeline ? ?? Do." in text


def test_markup_in_the_text_is_drawn_not_parsed() -> None:
    cv = faithful_document().model_copy(update={"summary": ("R&D on <b>bold</b> & <para> tags.",)})

    assert "R&D on <b>bold</b> & <para> tags." in _text(render_pdf(cv))


def test_control_characters_are_dropped_as_for_the_docx() -> None:
    cv = faithful_document().model_copy(
        update={
            "header": CvHeader(name="Alex\x0cExample"),
            "summary": ("Architect\x0c of platforms\x00\x7f\x85\x9f.",),
        }
    )

    data = render_pdf(cv)

    assert "AlexExample" in _text(data)
    assert "Architect of platforms." in _text(data)
    assert "?" not in _text(data)
    metadata = _reader(data).metadata
    assert metadata is not None
    assert metadata.author == "AlexExample"


def test_an_empty_section_leaves_no_heading() -> None:
    lines = _lines(render_pdf(CvDocument(header=CvHeader(name="Alex Example"))))

    assert lines == ["Alex Example"]


def test_an_entry_without_period_technologies_or_bullets_is_its_heading_only() -> None:
    cv = CvDocument(
        header=CvHeader(name="Alex Example"),
        experience=(ExperienceEntry(employer="Example Corp", role="Architect"),),
    )

    assert _lines(render_pdf(cv)) == ["Alex Example", "Experience", "Architect, Example Corp"]
