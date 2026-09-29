"""The field list's values: the confirmed CV, and the exported CV file only once it exists."""

from pathlib import Path

from propulse.adapters.export import FileExporter
from propulse.adapters.render.docx import render_docx
from propulse.adapters.render.pdf import render_pdf
from propulse.composition import exported_cv
from propulse.config.settings import Settings
from propulse.domain.ats import anticipate
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.pipeline.field_list import FieldListValues
from tests.fixtures.scoring import cv_version

UNKNOWN_HOST = "https://careers.acme.fr/job/9"


def _cv_value(values: FieldListValues) -> str:
    target = values.fill(uuid7(), anticipate(UNKNOWN_HOST))
    return next(field.value for field in target.fields if field.label == "CV")


def test_the_cv_file_is_filled_only_once_the_offer_s_cv_is_exported(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    version = cv_version()
    offer_id = uuid7()
    values = FieldListValues(lambda: version, exported_cv(exporter))

    def cv_value() -> str:
        target = values.fill(offer_id, anticipate(UNKNOWN_HOST))
        return next(field.value for field in target.fields if field.label == "CV")

    assert cv_value() == ""
    exporter.export(offer_id, version.cv_document, "en")
    assert cv_value() == exporter.host_path(offer_id, version.cv_document)


def test_no_confirmed_cv_leaves_every_value_empty() -> None:
    def none() -> InputVersion | None:
        return None

    values = FieldListValues(none, lambda offer_id, document: "C:\\x.docx")

    assert _cv_value(values) == ""


def test_a_missing_file_leaves_the_cv_empty_but_fills_the_header() -> None:
    values = FieldListValues(cv_version, lambda offer_id, document: None)

    target = values.fill(uuid7(), anticipate(UNKNOWN_HOST))

    fields = {field.label: field.value for field in target.fields}
    assert fields["CV"] == ""
    assert fields["Email"] == "alex@example.com"
