"""The field list's values: the confirmed CV, and the latest frozen version's CV file."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.export import FileExporter
from propulse.adapters.render.docx import render_docx
from propulse.adapters.render.pdf import render_pdf
from propulse.composition import exported_cv
from propulse.config.settings import Settings
from propulse.domain.ats import anticipate
from propulse.domain.cv import CvDocument
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.domain.packages import NewPackageSnapshot, PackageContent
from propulse.pipeline.field_list import FIELD_VALUES_FAILED_EVENT, FieldListValues
from propulse.ports.errors import StoreError
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.packages import MemoryPackageSnapshots
from tests.fixtures.scoring import cv_version

UNKNOWN_HOST = "https://careers.acme.fr/job/9"


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _cv_value(values: FieldListValues, offer_id: UUID | None = None) -> str:
    target = values.fill(offer_id or uuid7(), anticipate(UNKNOWN_HOST))
    return next(field.value for field in target.fields if field.label == "CV")


def _frozen(offer_id: UUID, version: int, host_path: str) -> NewPackageSnapshot:
    content = PackageContent(
        adaptation_run_key="a" * 16,
        target_language="en",
        cv_document=cv_version().cv_document,
        field_list=anticipate(UNKNOWN_HOST),
    )
    return NewPackageSnapshot(
        **dict(content),
        application_id=uuid7(),
        offer_id=offer_id,
        package_version=version,
        block="",
        docx_host_path=host_path,
        docx_hash="h",
        pdf_host_path=host_path,
        pdf_hash="h",
    )


def test_the_cv_file_is_the_latest_frozen_version_once_its_file_exists(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    snapshots = MemoryPackageSnapshots()
    version = cv_version()
    offer_id = uuid7()
    values = FieldListValues(lambda: version, exported_cv(exporter, snapshots))

    assert _cv_value(values, offer_id) == ""
    first = exporter.export(offer_id, 1, version.cv_document, "en")
    snapshots.add(_frozen(offer_id, 1, first.host_path))
    assert _cv_value(values, offer_id) == first.host_path
    snapshots.add(_frozen(offer_id, 2, "C:\\stored\\elsewhere.docx"))
    assert _cv_value(values, offer_id) == ""  # version 2's file is not on disk
    second = exporter.export(offer_id, 2, version.cv_document, "en")
    assert _cv_value(values, offer_id) == second.host_path  # the path checked is the one given
    assert second.host_path != first.host_path


def test_before_any_copy_the_unversioned_export_is_the_cv_file(tmp_path: Path) -> None:
    exporter = FileExporter(Settings(data_dir=tmp_path), render_docx, render_pdf)
    version = cv_version()
    offer_id = uuid7()
    values = FieldListValues(lambda: version, exported_cv(exporter, MemoryPackageSnapshots()))
    assert _cv_value(values, offer_id) == ""
    legacy = tmp_path / "offers" / str(offer_id) / "Alex Example - CV.docx"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"a 3.1 export")

    assert _cv_value(values, offer_id) == legacy.as_posix()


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


def test_an_unreadable_snapshot_store_leaves_the_cv_empty_and_is_recorded(
    sink: RecordingSink,
) -> None:
    def broken(offer_id: UUID, document: CvDocument) -> str | None:
        raise StoreError("the store failed to read the package snapshots")

    values = FieldListValues(cv_version, broken)

    target = values.fill(uuid7(), anticipate(UNKNOWN_HOST))

    fields = {field.label: field.value for field in target.fields}
    assert (fields["CV"], fields["Email"]) == ("", "alex@example.com")
    [entry] = sink.by_event(FIELD_VALUES_FAILED_EVENT)
    assert entry.payload == {"error_type": "StoreError"}
