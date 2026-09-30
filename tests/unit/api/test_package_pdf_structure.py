"""The ``.pdf`` beside the ``.docx`` and the structure line on the surfaces (story 3.6)."""

from collections.abc import Iterator
from html import escape

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.package_page import (
    PDF_PREFIX,
    SCRIPT,
    STRUCTURE_FAILED,
    render_package_page,
)
from propulse.domain.adaptation import Adaptation
from propulse.domain.cv_structure import CHECK_LABELS, CHECKS
from tests.fixtures.adaptation import HOST_PATH, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import Rig
from tests.fixtures.scoring import offer

PAGE = {"X-ProPulse-Client": "page"}


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _adapted(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")


def test_the_package_route_answers_both_paths_and_the_block_names_the_docx(rig: Rig) -> None:
    _adapted(rig)

    response = TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)

    data = response.json()["data"]
    host = HOST_PATH.format(offer_id=rig.offers.offers[0].id, version=1, name="Alex Example")
    assert data["host_path"] == host
    assert data["pdf_host_path"] == host.removesuffix(".docx") + ".pdf"
    assert data["block"].endswith(f"--- CV file ---\n{host}")
    assert ".pdf" not in data["block"]


def test_the_package_records_both_paths(rig: Rig, sink: RecordingSink) -> None:
    _adapted(rig)

    TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)

    [entry] = sink.by_event("package.frozen")
    assert entry.detail is not None
    assert str(entry.detail["host_path"]).endswith(" - CV.docx")
    assert str(entry.detail["pdf_host_path"]).endswith(" - CV.pdf")


def test_the_copy_script_states_both_paths() -> None:
    assert "path=e.data.host_path;" in SCRIPT
    assert 'pdf=e.data.pdf_host_path||"";' in SCRIPT
    assert f'"{PDF_PREFIX}"+pdf+")"' in SCRIPT


def test_the_page_shows_a_complete_structure_and_the_pdf_path_before_copy(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)

    html = rig.client.get("/offers/1/package").text

    assert f"Structure: {len(CHECKS)}/{len(CHECKS)} standard checks" in html
    assert STRUCTURE_FAILED not in html
    host = HOST_PATH.format(offer_id=rig.offers.offers[0].id, version=1, name="Alex Example")
    pdf = host.removesuffix(".docx") + ".pdf"
    assert f"with a PDF of the same CV at <code>{escape(pdf)}</code>" in html
    assert rig.exporter.exported == []


def test_a_page_without_a_known_pdf_path_says_it_goes_beside() -> None:
    adaptation = Adaptation(
        offer_id=offer().id,
        run_key="0" * 16,
        cache_key="0" * 16,
        cv_version=1,
        prompt_version="p",
        target_language="en",
        cv_document=adapted_document(),
        created_at="2026-09-29T00:00:00.000Z",
    )

    html = render_package_page(offer(), adaptation, "block", "C:\\cv.docx")

    assert "with a PDF of the same CV beside it" in html


def test_the_page_names_each_failed_structure_check() -> None:
    document = adapted_document()
    first = document.experience[0]
    sparse = document.model_copy(
        update={
            "summary": (),
            "experience": (first.model_copy(update={"bullets": ()}), *document.experience[1:]),
        }
    )
    adaptation = Adaptation(
        offer_id=offer().id,
        run_key="0" * 16,
        cache_key="0" * 16,
        cv_version=1,
        prompt_version="p",
        target_language="en",
        cv_document=sparse,
        created_at="2026-09-29T00:00:00.000Z",
    )

    html = render_package_page(offer(), adaptation, "block", "C:\\cv.docx", "C:\\cv.pdf")

    assert f"Structure: {len(CHECKS) - 2}/{len(CHECKS)} standard checks" in html
    assert f"<li>{escape(CHECK_LABELS['summary'])}</li>" in html
    assert f"<li>{escape(CHECK_LABELS['entry_bullets'])}</li>" in html
    assert "entry_bullets" not in html
    assert "<code>C:\\cv.pdf</code>" in html
