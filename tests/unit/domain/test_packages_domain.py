"""The frozen package's domain (story 3.10A): the block, the content and its comparison."""

import pytest
from pydantic import ValidationError

from propulse.domain.ats import anticipate, with_values
from propulse.domain.cv import CvHeader
from propulse.domain.packages import (
    CV_FILE_LABEL,
    NewPackageSnapshot,
    PackageAnswer,
    PackageBlock,
    PackageContent,
    content_equal,
)
from tests.fixtures.adaptation import adapted_document

PATH = "C:\\Users\\bruno\\ProPulse\\offers\\x\\v1\\Alex Example - CV.docx"
UNKNOWN = "https://careers.acme.fr/job/9"
MOTIVATION = "Cover letter / motivation"
WHY = "Why this role"
HEADER = CvHeader(
    name="Alex  Example",
    contacts=(
        "+33 6 00 00 00 00",
        "Email: alex@example.com",
        "LinkedIn: linkedin.com/in/alex-example,",
    ),
)


def _content(**changes: object) -> PackageContent:
    fields: dict[str, object] = {
        "adaptation_run_key": "a" * 16,
        "answers_run_key": "b" * 16,
        "target_language": "en",
        "cv_document": adapted_document(),
        "answers": (PackageAnswer(field=MOTIVATION, text="Mine."),),
        "field_list": with_values(anticipate(UNKNOWN), HEADER, ""),
    }
    return PackageContent.model_validate(fields | changes)


def test_the_block_follows_the_field_list_and_ends_with_the_cv_file() -> None:
    target = with_values(anticipate(UNKNOWN), HEADER, "")
    answers = (PackageAnswer(field=MOTIVATION, text="Mine."), PackageAnswer(field=WHY, text="RAG."))

    block = PackageBlock.of(target, answers, PATH)

    assert block.text() == (
        "--- First name ---\nAlex\n"
        "--- Last name ---\nExample\n"
        "--- Email ---\nalex@example.com\n"
        "--- Phone ---\n+33 6 00 00 00 00\n"
        f"--- CV ---\n{PATH}\n"
        "--- LinkedIn ---\nhttps://linkedin.com/in/alex-example\n"
        f"--- {MOTIVATION} ---\nMine.\n"
        f"--- {WHY} ---\nRAG.\n"
        f"--- {CV_FILE_LABEL} ---\n{PATH}"
    )


def test_an_open_question_without_an_answer_is_an_empty_line() -> None:
    target = with_values(anticipate(UNKNOWN), CvHeader(name="Alex Example"), "")

    lines = PackageBlock.of(target, (), PATH).text().split("\n")

    assert lines[lines.index(f"--- {MOTIVATION} ---") + 1] == ""
    assert lines[lines.index(f"--- {WHY} ---") + 1] == ""
    assert lines[lines.index("--- Email ---") + 1] == ""
    assert lines[-1] == PATH


def test_an_answer_keeps_its_lines_and_escapes_a_marker_line() -> None:
    text = "First.\r\nSecond.\r--- Salary ---\n  --- Notice --- \nLast --- line ---"
    target = anticipate(UNKNOWN)

    block = PackageBlock.of(target, (PackageAnswer(field=WHY, text=text),), PATH).text()

    expected = "First.\nSecond.\n --- Salary ---\n   --- Notice --- \nLast --- line ---"
    assert f"--- {WHY} ---\n{expected}\n--- {CV_FILE_LABEL} ---" in block
    markers = [line for line in block.split("\n") if line.startswith("--- ")]
    assert len(markers) == len(target.fields) + 1


def test_the_host_path_keeps_its_spacing_and_loses_only_line_breaks() -> None:
    path = "/Users/bruno/Library/Application Support/Pro  Pulse/v1/cv.docx"

    assert PackageBlock.of(anticipate(UNKNOWN), (), path).entries[-1].value == path
    broken = PackageBlock.of(anticipate(UNKNOWN), (), "/data/a\r\nb\tc")
    assert broken.entries[-1].value == "/data/a b\tc"


def test_an_answer_of_a_field_not_in_the_list_is_not_copied() -> None:
    block = PackageBlock.of(anticipate(UNKNOWN), (PackageAnswer(field="Gone", text="x"),), PATH)

    assert "Gone" not in block.text()


def test_equal_contents_ignore_the_cv_file_path_only() -> None:
    first = _content().with_cv_path(PATH)
    second = _content().with_cv_path(PATH.replace("v1", "v2"))

    assert content_equal(first, second)
    assert content_equal(_content(answers_run_key=None), _content())
    assert not content_equal(_content(adaptation_run_key="c" * 16), _content())
    assert not content_equal(_content(target_language="fr"), _content())
    assert not content_equal(_content(answers=(PackageAnswer(field=MOTIVATION),)), _content())
    other = with_values(anticipate(UNKNOWN), CvHeader(name="Someone Else"), "")
    assert not content_equal(_content(field_list=other), _content())


def test_with_cv_path_fills_every_file_field_and_nothing_else() -> None:
    content = _content().with_cv_path("C:\\x\nv1\\cv.docx")

    values = {field.label: field.value for field in content.field_list.fields}
    assert values["CV"] == "C:\\x v1\\cv.docx"
    assert values["Email"] == "alex@example.com"
    assert _content().field_list.fields[4].value == ""


def test_a_snapshot_version_counts_from_one() -> None:
    fields = dict(_content()) | {
        "application_id": "00000000-0000-0000-0000-000000000001",
        "offer_id": "00000000-0000-0000-0000-000000000002",
        "block": "",
        "docx_host_path": PATH,
        "docx_hash": "h",
        "pdf_host_path": PATH,
        "pdf_hash": "h",
    }

    assert NewPackageSnapshot.model_validate(fields | {"package_version": 1}).package_version == 1
    with pytest.raises(ValidationError):
        NewPackageSnapshot.model_validate(fields | {"package_version": 0})
    with pytest.raises(ValidationError):
        _content(adaptation_run_key="not a key")
