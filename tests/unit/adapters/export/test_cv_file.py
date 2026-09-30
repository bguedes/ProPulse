"""The export adapter: the rendered files on disk, per package version, and the host paths."""

import io
import os
import re
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import docx
import pypdf
import pytest
from docx.oxml.ns import qn

from propulse.adapters.export import (
    FALLBACK_FILE_NAME,
    FALLBACK_PDF_NAME,
    LEGACY_FILE_NAME,
    OFFERS_DIR,
    FileExporter,
    cv_file_name,
    host_path,
    on_host,
    pdf_file_name,
)
from propulse.adapters.render.docx import render_docx
from propulse.adapters.render.pdf import render_pdf
from propulse.config.settings import Settings
from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.export import ExportResult
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import TargetLanguage
from propulse.ports.errors import ExportFailed, StoreError
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.persona import faithful_document

CV_FILE: Final = "Alex Example - CV.docx"
PDF_FILE: Final = "Alex Example - CV.pdf"


def _host_settings(data_dir: Path) -> Settings:
    return Settings(data_dir=data_dir, host_data_dir="/host")


def _pdf_text(data: bytes) -> str:
    return "\n".join(page.extract_text() for page in pypdf.PdfReader(io.BytesIO(data)).pages)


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


@pytest.mark.parametrize(("language", "tag"), [("en", "en-GB"), ("fr", "fr-FR")])
def test_the_docx_carries_the_cvs_language(language: TargetLanguage, tag: str) -> None:
    data = render_docx(faithful_document(), language)

    document = docx.Document(io.BytesIO(data))
    assert document.core_properties.language == tag
    styles = zipfile.ZipFile(io.BytesIO(data)).read("word/styles.xml").decode("utf-8")
    assert "en-US" not in re.findall(r'<w:lang w:val="([^"]+)"', styles)
    normal = document.styles["Normal"].element.rPr
    assert normal is not None
    assert normal.find(qn("w:lang")).get(qn("w:val")) == tag
    defaults = document.styles.element.find(qn("w:docDefaults"))
    assert defaults is not None
    assert {lang.get(qn("w:val")) for lang in defaults.iter(qn("w:lang"))} == {tag}


def test_control_characters_from_a_pdf_are_dropped_not_fatal() -> None:
    pdf_like = faithful_document()
    first = pdf_like.experience[0]
    cv = pdf_like.model_copy(
        update={
            "header": pdf_like.header.model_copy(update={"name": "Alex\x0cExample"}),
            "summary": ("Architect\x0c of platforms\x00.", "Tabs\tstay\x7f\x85\x9f."),
            "experience": (
                first.model_copy(update={"bullets": ("Led\x0b the\x1f team.", *first.bullets)}),
                *pdf_like.experience[1:],
            ),
        }
    )

    data = render_docx(cv)

    texts = _texts(data)
    assert texts[0] == "AlexExample"
    assert "Architect of platforms. Tabs\tstay." in texts
    assert "Led the team." in texts
    assert docx.Document(io.BytesIO(data)).core_properties.author == "AlexExample"


def test_an_empty_section_leaves_no_heading() -> None:
    texts = _texts(render_docx(CvDocument(header=CvHeader(name="Alex Example"))))

    assert texts == ["Alex Example"]


def test_a_nameless_cv_is_titled_cv() -> None:
    data = render_docx(CvDocument(header=CvHeader(name=" ")))

    assert docx.Document(io.BytesIO(data)).core_properties.title == "CV"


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


def test_a_dot_dot_path_is_normalised_before_it_is_placed() -> None:
    settings = Settings(data_dir=Path("/data"), host_data_dir="/host")
    escaping = Path("/data/inbox/../../etc/cv.docx")

    assert not on_host(settings, escaping)
    assert host_path(settings, escaping) == "/etc/cv.docx"
    assert host_path(settings, Path("/data/inbox/../cv.docx")) == "/host/cv.docx"


def test_the_export_writes_the_offer_file_and_answers_its_host_path(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, host_data_dir="C:\\Users\\bruno\\ProPulse")
    exporter = FileExporter(settings, render_docx, render_pdf)
    offer_id = uuid7()

    result = exporter.export(offer_id, 1, faithful_document(), "en")

    written = tmp_path / OFFERS_DIR / str(offer_id) / "v1" / CV_FILE
    assert written.is_file()
    assert result.host_path == f"C:\\Users\\bruno\\ProPulse\\offers\\{offer_id}\\v1\\{CV_FILE}"
    assert result.file_hash == short_hash(written.read_bytes())
    assert _texts(written.read_bytes())[0] == "Alex Example"
    assert sorted(path.name for path in written.parent.iterdir()) == [CV_FILE, PDF_FILE]
    assert exporter.host_path(offer_id, 1, faithful_document()) == result.host_path
    pdf = written.parent / PDF_FILE
    assert result.pdf_host_path == f"C:\\Users\\bruno\\ProPulse\\offers\\{offer_id}\\v1\\{PDF_FILE}"
    assert exporter.pdf_host_path(offer_id, 1, faithful_document()) == result.pdf_host_path
    assert pdf.read_bytes() == render_pdf(faithful_document(), "en")
    assert result.pdf_file_hash == short_hash(pdf.read_bytes())
    assert "Alex Example" in _pdf_text(pdf.read_bytes())


def test_a_new_export_replaces_the_file(tmp_path: Path) -> None:
    exporter = FileExporter(_host_settings(tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    exporter.export(offer_id, 1, faithful_document(), "en")

    result = exporter.export(offer_id, 1, adapted_document(), "en")

    written = tmp_path / OFFERS_DIR / str(offer_id) / "v1" / CV_FILE
    assert result.host_path == f"/host/offers/{offer_id}/v1/{CV_FILE}"
    assert any("PROPULSE-ADAPTED" in text for text in _texts(written.read_bytes()))
    assert "PROPULSE-ADAPTED" in _pdf_text((written.parent / PDF_FILE).read_bytes())
    assert len(list(written.parent.iterdir())) == 2


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Alex Example", "Alex Example - CV.docx"),
        ('A<l>e:x"/\\|?*  Example', "Alex Example - CV.docx"),
        ("Alex\x0c\tExample\x00\x1b", "Alex Example - CV.docx"),
        ("Alex : Example", "Alex Example - CV.docx"),
        ("  Alex   Example. . ", "Alex Example - CV.docx"),
        ("Zoë Müller-Łukasz", "Zoë Müller-Łukasz - CV.docx"),
        ("", FALLBACK_FILE_NAME),
        (" ?*:. ", FALLBACK_FILE_NAME),
        ("x" * 300, "x" * 100 + " - CV.docx"),
    ],
)
def test_the_file_is_named_after_the_header_and_safe_on_windows(name: str, expected: str) -> None:
    assert cv_file_name(name) == expected
    assert pdf_file_name(name) == expected.removesuffix(".docx") + ".pdf"


def test_a_header_without_a_name_gives_the_fallback_file(tmp_path: Path) -> None:
    exporter = FileExporter(_host_settings(tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    nameless = faithful_document().model_copy(update={"header": CvHeader(name=" ")})

    result = exporter.export(offer_id, 1, nameless, "en")

    assert result.host_path == f"/host/offers/{offer_id}/v1/{FALLBACK_FILE_NAME}"
    assert result.pdf_host_path == f"/host/offers/{offer_id}/v1/{FALLBACK_PDF_NAME}"
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    assert sorted(path.name for path in folder.iterdir()) == [FALLBACK_FILE_NAME, FALLBACK_PDF_NAME]


def test_an_export_removes_the_older_cv_files_of_the_offer(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    folder.mkdir(parents=True)
    (folder / LEGACY_FILE_NAME).write_bytes(b"an export under the old name")
    (folder / "Alex Former - CV.docx").write_bytes(b"an export under a former header name")
    (folder / "Alex Former - CV.pdf").write_bytes(b"a PDF under a former header name")
    (folder / FALLBACK_PDF_NAME).write_bytes(b"a PDF of a nameless header")
    (folder / "notes.txt").write_text("kept", encoding="utf-8")
    (folder / "offer.pdf").write_bytes(b"not a CV")

    exporter.export(offer_id, 1, faithful_document(), "en")

    assert sorted(path.name for path in folder.iterdir()) == [
        CV_FILE,
        PDF_FILE,
        "notes.txt",
        "offer.pdf",
    ]


def test_a_pdf_without_a_matching_cv_docx_is_kept(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    folder.mkdir(parents=True)
    (folder / "Acme - CV.pdf").write_bytes(b"a PDF Bruno dropped here")

    exporter.export(offer_id, 1, faithful_document(), "en")

    assert sorted(path.name for path in folder.iterdir()) == ["Acme - CV.pdf", CV_FILE, PDF_FILE]


def test_a_french_export_writes_a_french_pdf(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()

    exporter.export(offer_id, 1, faithful_document(), "fr")

    pdf = (tmp_path / OFFERS_DIR / str(offer_id) / "v1" / PDF_FILE).read_bytes()
    text = _pdf_text(pdf)
    for label in ("Profil", "Expérience", "Formation", "Certifications", "Langues"):
        assert label in text
    assert "Summary" not in text
    assert pypdf.PdfReader(io.BytesIO(pdf)).trailer["/Root"]["/Lang"] == "fr-FR"


def test_a_failed_pdf_rename_restores_the_docx_and_leaves_no_stray_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer_id = uuid7()
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    exporter.export(offer_id, 1, faithful_document(), "en")
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    real_replace = os.replace

    def replace(source: object, target: object) -> None:
        if str(target).endswith(PDF_FILE):
            raise PermissionError("denied")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", replace)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.export(offer_id, 1, adapted_document(), "en")

    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_failed_pdf_rename_on_a_first_export_leaves_no_docx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer_id = uuid7()
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    real_replace = os.replace

    def replace(source: object, target: object) -> None:
        if str(target).endswith(PDF_FILE):
            raise PermissionError("denied")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", replace)

    with pytest.raises(ExportFailed):
        exporter.export(offer_id, 1, faithful_document(), "en")

    assert not (tmp_path / OFFERS_DIR / str(offer_id) / "v1").exists()


def test_a_second_export_leaves_no_backup(tmp_path: Path) -> None:
    offer_id = uuid7()
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    exporter.export(offer_id, 1, faithful_document(), "en")

    exporter.export(offer_id, 1, adapted_document(), "en")

    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    assert sorted(path.name for path in folder.iterdir()) == [CV_FILE, PDF_FILE]


def test_the_fallback_file_survives_the_removal_of_the_legacy_name(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    nameless = CvDocument(header=CvHeader(name=""))
    exporter.export(offer_id, 1, nameless, "en")

    exporter.export(offer_id, 1, nameless, "en")  # CV.docx and cv.docx may be one file

    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    assert sorted(path.name.casefold() for path in folder.iterdir()) == [
        LEGACY_FILE_NAME,
        FALLBACK_PDF_NAME.casefold(),
    ]
    assert _texts((folder / FALLBACK_FILE_NAME).read_bytes()) == [""]


def test_the_file_is_flushed_before_it_takes_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    order: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(handle: int) -> None:
        order.append("fsync")
        real_fsync(handle)

    def replace(source: str, target: object) -> None:
        order.append("replace")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.fsync", fsync)
    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", replace)

    exporter.export(uuid7(), 1, faithful_document(), "en")

    staged_then_renamed = ["fsync", "fsync", "replace", "replace"]
    expected = staged_then_renamed if os.name == "nt" else [*staged_then_renamed, "fsync"]
    assert order == expected


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX permission bits")
def test_the_file_is_readable_by_everyone(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()

    exporter.export(offer_id, 1, faithful_document(), "en")

    written = tmp_path / OFFERS_DIR / str(offer_id) / "v1" / CV_FILE
    assert written.stat().st_mode & 0o777 == 0o644
    assert (written.parent / PDF_FILE).stat().st_mode & 0o777 == 0o644


def test_a_render_failure_is_an_export_failure_naming_no_content(tmp_path: Path) -> None:
    def broken(cv: CvDocument, language: str) -> bytes:
        raise RuntimeError(cv.header.name)

    exporter = FileExporter(Settings(data_dir=tmp_path), broken, render_pdf)

    with pytest.raises(ExportFailed) as raised:
        exporter.export(uuid7(), 1, faithful_document(), "en")

    assert "Alex" not in str(raised.value)
    assert ".docx" in str(raised.value)
    assert not (tmp_path / OFFERS_DIR).exists()


def test_a_pdf_render_failure_replaces_neither_file(tmp_path: Path) -> None:
    def broken(cv: CvDocument, language: str) -> bytes:
        raise RuntimeError(cv.header.name)

    offer_id = uuid7()
    FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf).export(
        offer_id, 1, faithful_document(), "en"
    )
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, broken)

    with pytest.raises(ExportFailed) as raised:
        exporter.export(offer_id, 1, adapted_document(), "en")

    assert "Alex" not in str(raised.value)
    assert ".pdf" in str(raised.value)
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_failed_second_staging_replaces_neither_file_and_leaves_no_temporary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer_id = uuid7()
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    exporter.export(offer_id, 1, faithful_document(), "en")
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    real_chmod = os.chmod
    calls: list[object] = []

    def chmod(path: object, mode: int) -> None:
        calls.append(path)
        if len(calls) == 2:
            raise PermissionError("denied")
        real_chmod(path, mode)  # type: ignore[arg-type]

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.chmod", chmod)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.export(offer_id, 1, adapted_document(), "en")

    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_a_write_failure_is_an_export_failure_and_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()

    def refuse(source: object, target: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", refuse)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.export(offer_id, 1, faithful_document(), "en")

    assert not (tmp_path / OFFERS_DIR / str(offer_id) / "v1").exists()


def test_a_data_dir_that_is_a_file_is_an_export_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "data"
    blocker.write_text("not a directory", encoding="utf-8")
    exporter = FileExporter(Settings(data_dir=blocker), render_docx, render_pdf)

    with pytest.raises(ExportFailed):
        exporter.export(uuid7(), 1, faithful_document(), "en")


# --------------------------------------------------------------------------- versions (3.10A)


def _names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def test_each_version_has_its_own_folder_and_an_earlier_one_is_never_touched(
    tmp_path: Path,
) -> None:
    exporter = FileExporter(_host_settings(tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    first = exporter.export(offer_id, 1, faithful_document(), "en")
    offer_folder = tmp_path / OFFERS_DIR / str(offer_id)
    before = {path.name: path.read_bytes() for path in (offer_folder / "v1").iterdir()}

    second = exporter.export(offer_id, 2, adapted_document(), "en")

    assert first.host_path == f"/host/offers/{offer_id}/v1/{CV_FILE}"
    assert second.host_path == f"/host/offers/{offer_id}/v2/{CV_FILE}"
    assert {path.name: path.read_bytes() for path in (offer_folder / "v1").iterdir()} == before
    assert _names(offer_folder) == ["v1", "v2"]
    assert exporter.exists(offer_id, 1, faithful_document())
    assert not exporter.exists(offer_id, 3, faithful_document())


def test_the_cleanup_stays_inside_the_version_folder(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    offer_folder = tmp_path / OFFERS_DIR / str(offer_id)
    offer_folder.mkdir(parents=True)
    (offer_folder / LEGACY_FILE_NAME).write_bytes(b"a 3.1 export, outside any version")
    exporter.export(offer_id, 1, CvDocument(header=CvHeader(name="Alex Former")), "en")

    exporter.export(offer_id, 2, faithful_document(), "en")

    assert _names(offer_folder) == [LEGACY_FILE_NAME, "v1", "v2"]
    assert _names(offer_folder / "v1") == ["Alex Former - CV.docx", "Alex Former - CV.pdf"]


def test_a_record_runs_between_the_temporaries_and_the_rename(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    seen: list[list[str]] = []

    def record(result: ExportResult, place: Callable[[], None]) -> None:
        seen.append(_names(folder))
        place()
        seen.append(_names(folder))

    result = exporter.export(offer_id, 1, faithful_document(), "en", record=record)

    staged, placed = seen
    assert len(staged) == 2 and all(name.endswith(".tmp") for name in staged)
    assert placed == [CV_FILE, PDF_FILE]
    assert _names(folder) == [CV_FILE, PDF_FILE]
    assert result.file_hash == short_hash((folder / CV_FILE).read_bytes())


def test_a_record_that_fails_before_placing_leaves_no_file_and_no_folder(
    tmp_path: Path,
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    exporter.export(offer_id, 1, faithful_document(), "en")

    def record(result: ExportResult, place: Callable[[], None]) -> None:
        raise StoreError("the insert failed")

    with pytest.raises(StoreError):
        exporter.export(offer_id, 2, adapted_document(), "en", record=record)

    offer_folder = tmp_path / OFFERS_DIR / str(offer_id)
    assert _names(offer_folder) == ["v1"]
    assert _names(offer_folder / "v1") == [CV_FILE, PDF_FILE]


def test_a_record_that_fails_after_placing_removes_the_placed_files(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()

    def record(result: ExportResult, place: Callable[[], None]) -> None:
        place()
        raise StoreError("the commit failed")

    with pytest.raises(StoreError):
        exporter.export(offer_id, 1, faithful_document(), "en", record=record)

    assert not (tmp_path / OFFERS_DIR / str(offer_id) / "v1").exists()


def test_a_failed_rename_inside_a_record_is_an_export_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    committed: list[bool] = []

    def refuse(source: object, target: object) -> None:
        raise PermissionError("denied")

    def record(result: ExportResult, place: Callable[[], None]) -> None:
        place()
        committed.append(True)

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", refuse)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.export(offer_id, 1, faithful_document(), "en", record=record)

    assert committed == []
    assert not (tmp_path / OFFERS_DIR / str(offer_id) / "v1").exists()


def test_writing_a_version_again_replaces_its_files_in_place(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    exporter.export(offer_id, 1, faithful_document(), "en")

    exporter.export(offer_id, 1, faithful_document(), "en")

    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    assert _names(folder) == [CV_FILE, PDF_FILE]


def test_a_record_is_refused_for_a_version_whose_files_exist(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    exporter.export(offer_id, 1, faithful_document(), "en")
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    called: list[bool] = []

    def record(result: ExportResult, place: Callable[[], None]) -> None:
        called.append(True)
        place()

    with pytest.raises(ValueError, match="new version only"):
        exporter.export(offer_id, 1, faithful_document(), "en", record=record)

    assert called == []
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_restore_writes_only_the_missing_files(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    exporter.export(offer_id, 1, faithful_document(), "en")
    folder = tmp_path / OFFERS_DIR / str(offer_id) / "v1"
    docx_bytes = (folder / CV_FILE).read_bytes()

    assert exporter.restore(offer_id, 1, faithful_document(), "en") == 0
    (folder / PDF_FILE).unlink()
    assert exporter.restore(offer_id, 1, faithful_document(), "en") == 1

    assert (folder / CV_FILE).read_bytes() == docx_bytes  # never replaced
    assert _names(folder) == [CV_FILE, PDF_FILE]
    (folder / CV_FILE).unlink()
    (folder / PDF_FILE).unlink()
    assert exporter.restore(offer_id, 1, faithful_document(), "en") == 2
    assert _names(folder) == [CV_FILE, PDF_FILE]


def test_a_failed_restore_is_an_export_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)

    def refuse(source: object, target: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr("propulse.adapters.export.cv_file.os.replace", refuse)

    with pytest.raises(ExportFailed, match="writable"):
        exporter.restore(uuid7(), 1, faithful_document(), "en")


def test_the_unversioned_export_is_found_by_its_header_name(tmp_path: Path) -> None:
    exporter = FileExporter(_host_settings(tmp_path), render_docx, render_pdf)
    offer_id = uuid7()
    assert exporter.legacy_host_path(offer_id, faithful_document()) is None
    folder = tmp_path / OFFERS_DIR / str(offer_id)
    folder.mkdir(parents=True)
    (folder / CV_FILE).write_bytes(b"a 3.1 export")

    assert exporter.legacy_host_path(offer_id, faithful_document()) == (
        f"/host/offers/{offer_id}/{CV_FILE}"
    )
