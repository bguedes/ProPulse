"""The export adapter: the rendered ``.docx`` on disk, read back, and the host path forms."""

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import docx
import pytest

from propulse.adapters.export import CV_FILE_NAME, OFFERS_DIR, FileExporter, host_path, on_host
from propulse.adapters.render.docx import render_docx
from propulse.config.settings import Settings
from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.ports.errors import ExportFailed
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.persona import faithful_document


def _texts(data: bytes) -> list[str]:
    return [paragraph.text for paragraph in docx.Document(io.BytesIO(data)).paragraphs]


def test_the_docx_holds_every_section_in_order() -> None:
    cv = faithful_document()

    document = docx.Document(io.BytesIO(render_docx(cv)))

    texts = [paragraph.text for paragraph in document.paragraphs]
    assert texts[0] == "Alex Example"
    assert texts[1:4] == [
        "Cloud Data Architect",
        "Berlin, Germany",
        "alex@example.com | +49 30 0000000",
    ]
    order = ["Summary", "Experience", "Education", "Certifications", "Languages"]
    assert [texts.index(heading) for heading in order] == sorted(
        texts.index(heading) for heading in order
    )
    assert "Lead Data Architect, Example Corp" in texts
    assert "Technologies: Python, Kubernetes, PostgreSQL" in texts
    assert "MSc Computer Science, Example University, 2014 - 2016" in texts
    assert "English — C2" in texts
    bullets = [
        p.text for p in document.paragraphs if p.style is not None and p.style.name == "List Bullet"
    ]
    assert bullets[0] == "Designed a retrieval platform serving 40 teams."
    certifications = texts[texts.index("Certifications") + 1 : texts.index("Languages")]
    assert certifications == ["Certified Cloud Architect, Example Cloud, 2022"]


def test_a_french_cv_gets_french_labels() -> None:
    texts = _texts(render_docx(faithful_document(), "fr"))

    order = ["Profil", "Expérience", "Formation", "Certifications", "Langues"]
    assert [texts.index(heading) for heading in order] == sorted(
        texts.index(heading) for heading in order
    )
    assert "Technologies : Python, Kubernetes, PostgreSQL" in texts
    assert not {"Summary", "Experience", "Education", "Languages"} & set(texts)


def test_the_metadata_is_the_cvs_own_not_the_templates() -> None:
    now = datetime(2026, 9, 24, 8, 30, tzinfo=UTC)

    data = render_docx(faithful_document(), "en", clock=lambda: now)

    properties = docx.Document(io.BytesIO(data)).core_properties
    assert properties.author == "Alex Example"
    assert properties.title == "Alex Example — CV"
    assert properties.created == properties.modified == now
    assert (properties.last_modified_by, properties.comments, properties.keywords) == ("", "", "")
    assert b"python-docx" not in zipfile.ZipFile(io.BytesIO(data)).read("docProps/core.xml")


def test_an_empty_section_leaves_no_heading() -> None:
    texts = _texts(render_docx(CvDocument(header=CvHeader(name="Alex Example"))))

    assert texts == ["Alex Example"]


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("C:\\Users\\bruno\\ProPulse", "C:\\Users\\bruno\\ProPulse\\inbox\\cv.docx"),
        ("C:\\Users\\bruno\\ProPulse\\", "C:\\Users\\bruno\\ProPulse\\inbox\\cv.docx"),
        ("\\\\nas\\bruno\\ProPulse", "\\\\nas\\bruno\\ProPulse\\inbox\\cv.docx"),
        (
            "/Users/bruno/Library/Application Support/ProPulse",
            "/Users/bruno/Library/Application Support/ProPulse/inbox/cv.docx",
        ),
        (None, "/data/inbox/cv.docx"),
        ("   ", "/data/inbox/cv.docx"),
    ],
)
def test_host_path_uses_the_host_data_dir(host: str | None, expected: str) -> None:
    settings = Settings(data_dir=Path("/data"), host_data_dir=host)

    assert host_path(settings, Path("/data/inbox/cv.docx")) == expected


def test_host_path_leaves_a_path_outside_the_data_dir_alone() -> None:
    settings = Settings(data_dir=Path("/data"), host_data_dir="/host")

    assert host_path(settings, Path("/elsewhere/cv.docx")) == "/elsewhere/cv.docx"
    assert not on_host(settings, Path("/elsewhere/cv.docx"))
    assert on_host(settings, Path("/data/x"))


def test_the_export_writes_the_offer_file_and_answers_its_host_path(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, host_data_dir="C:\\Users\\bruno\\ProPulse")
    exporter = FileExporter(settings, render_docx)
    offer_id = uuid7()

    result = exporter.export(offer_id, faithful_document(), "en")

    written = tmp_path / OFFERS_DIR / str(offer_id) / CV_FILE_NAME
    assert written.is_file()
    assert result.host_path == f"C:\\Users\\bruno\\ProPulse\\offers\\{offer_id}\\cv.docx"
    assert result.file_hash == short_hash(written.read_bytes())
    assert _texts(written.read_bytes())[0] == "Alex Example"
    assert [path.name for path in written.parent.iterdir()] == [CV_FILE_NAME]


def test_a_new_export_replaces_the_file(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path, host_data_dir="/host"), render_docx)
    offer_id = uuid7()
    exporter.export(offer_id, faithful_document(), "en")

    result = exporter.export(offer_id, adapted_document(), "en")

    written = tmp_path / OFFERS_DIR / str(offer_id) / CV_FILE_NAME
    assert result.host_path == f"/host/offers/{offer_id}/cv.docx"
    assert any("PROPULSE-ADAPTED" in text for text in _texts(written.read_bytes()))
    assert len(list(written.parent.iterdir())) == 1


def test_a_render_failure_is_an_export_failure_naming_no_content(tmp_path: Path) -> None:
    def broken(cv: CvDocument, language: str) -> bytes:
        raise RuntimeError(cv.header.name)

    exporter = FileExporter(Settings(data_dir=tmp_path), broken)

    with pytest.raises(ExportFailed) as raised:
        exporter.export(uuid7(), faithful_document(), "en")

    assert "Alex" not in str(raised.value)
    assert not (tmp_path / OFFERS_DIR).exists()


def test_a_write_failure_is_an_export_failure_and_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx)
    offer_id = uuid7()

    def refuse(source: object, target: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", refuse)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.export(offer_id, faithful_document(), "en")

    assert list((tmp_path / OFFERS_DIR / str(offer_id)).iterdir()) == []


def test_a_data_dir_that_is_a_file_is_an_export_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "data"
    blocker.write_text("not a directory", encoding="utf-8")
    exporter = FileExporter(Settings(data_dir=blocker), render_docx)

    with pytest.raises(ExportFailed):
        exporter.export(uuid7(), faithful_document(), "en")
