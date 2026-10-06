"""Story 6.5 end to end in a real, headed browser on the local Greenhouse-like fixture.

Marked ``browser``: deselected by default, run with ``uv run pytest -m browser --no-cov``. The
production operation runs: the 6.4 read stores the observed list, Copy Package's own freeze
writes version 1 (its ``.docx`` into a temporary upload root), the plan is built from that
snapshot alone and the real driver types it into the fixture form, then hands the window over.

The Offer's apply URL is a Greenhouse form URL, so the production readability, form key and
resolver apply unchanged; a test-only port double maps that URL to the loopback fixture page on
the way to the driver, and the page it read back to the Greenhouse URL on the way back. Only the
loopback fixture server is admitted (the test-only policy and floor); no real site is opened.
The witness: the fixture server receives zero ``/submitted`` requests, and the window holds the
one-window slot until the test closes it.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from companion import launcher
from companion.driver import DriverStop, FormDriver, visible_launcher
from propulse.domain.cv import CvDocument
from propulse.domain.driver import (
    FALLBACK_BANNERS,
    DriverStatus,
    FilledKind,
    FillEntry,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
)
from propulse.domain.export import ExportResult
from propulse.domain.offers import TargetLanguage
from propulse.domain.prefill import PlanSkip, PrefillPlan, outcome_of
from propulse.domain.prefill_press import PressResult
from propulse.pipeline.field_reading import FieldReading
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.prefill import Prefill
from propulse.pipeline.prefill_flow import PrefillFlow
from propulse.ports.export import Record
from tests.fixtures.adaptation import FakeExporter, adapted_document
from tests.fixtures.forms.server import (
    SUBMIT_EVENT,
    SUBMITTED,
    FixtureServer,
    admit_loopback,
    fixture_server,
    no_floor,
)
from tests.fixtures.package_rig import Rig

pytestmark = pytest.mark.browser

GREENHOUSE_APPLY = "https://job-boards.greenhouse.io/acme/jobs/4242"
GREENHOUSE_HOST = "job-boards.greenhouse.io"
FIXTURE_PAGE = "greenhouse_like.html"
QUESTION = "Describe a system you took to production"
SHORT_QUESTION = "Why this team?"
ANSWER = "A retrieval platform for four business lines.\nIt ran on a managed vector store."
SHORT_ANSWER = "Because the team ships to production."


class MappedDriver:
    """The real driver behind the Greenhouse URL: requests go to the fixture page, answers
    come back named as the Greenhouse form, and every plan is kept for the assertions."""

    def __init__(self, driver: FormDriver, page_url: str) -> None:
        self._driver = driver
        self._page_url = page_url
        self.plans: list[FillPlan] = []

    def read_form(self, request: FormRequest) -> ObservedForm:
        assert request.url == GREENHOUSE_APPLY
        form = self._driver.read_form(FormRequest(url=self._page_url))
        return form.model_copy(update={"host": GREENHOUSE_HOST, "page_url": GREENHOUSE_APPLY})

    def fill_form(self, plan: FillPlan) -> FillResult:
        assert plan.url == GREENHOUSE_APPLY
        self.plans.append(plan)
        result = self._driver.fill_form(plan.model_copy(update={"url": self._page_url}))
        return result.model_copy(update={"host": GREENHOUSE_HOST})


class WritingExporter(FakeExporter):
    """The fake exporter, writing a stub ``.docx`` where the version's host path says."""

    def export(
        self,
        offer_id: UUID,
        version: int,
        document: CvDocument,
        target_language: TargetLanguage,
        *,
        record: Record | None = None,
    ) -> ExportResult:
        path = Path(self.host_path(offer_id, version, document))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"PK\x03\x04 fixture docx\n")
        return super().export(offer_id, version, document, target_language, record=record)


@pytest.fixture(scope="module")
def channel() -> str:
    chosen = launcher.browser_channel(os.environ)
    assert chosen is not None, "PROPULSE_BROWSER_CHANNEL names no supported browser"
    return chosen


@pytest.fixture
def server() -> Iterator[FixtureServer]:
    with fixture_server() as running:
        yield running


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    root = tmp_path / "offers"
    root.mkdir()
    return root


@pytest.fixture
def driven(channel: str, upload_root: Path) -> Iterator[tuple[FormDriver, DriverStop]]:
    stop = DriverStop()
    driver = FormDriver(
        admit_loopback,
        launcher=visible_launcher(channel),
        stop=stop,
        upload_root=upload_root,
        floor=no_floor,
        poll_seconds=0.1,
    )
    yield driver, stop
    stop.close(timeout=30)
    _wait(driver)


def _wait(driver: FormDriver) -> None:
    worker = driver._worker
    if worker is not None:
        worker.join(timeout=30)
        assert not worker.is_alive(), "the driver's window was not closed"


def _rig(upload_root: Path) -> Rig:
    rig = Rig()
    exporter = WritingExporter()
    exporter.template = str(upload_root / "{offer_id}" / "v{version}" / "{name} - CV.docx")
    rig.exporter = exporter
    rig.service._exporter = exporter  # the one exporter of this rig's Copy Package
    return rig


def test_the_form_is_frozen_filled_from_the_snapshot_handed_over_and_never_sent(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer, upload_root: Path
) -> None:
    driver, stop = driven
    rig = _rig(upload_root)
    mapped = MappedDriver(driver, server.url(FIXTURE_PAGE))
    driving = FormDriving(mapped)
    reading = FieldReading(driving, rig.observed, rig.field_lists)
    prefill = Prefill(
        ManualOfferService(rig.offers).get,
        rig.service.package,
        rig.field_lists,
        rig.observed,
        driving,
        rig.prefills,
        application=rig.applications.for_offer,
        file_hashes=lambda snapshot: rig.exporter.file_hashes(
            snapshot.offer_id, snapshot.package_version, snapshot.cv_document
        ),
    )
    with rig.client:
        rig.add(apply_url=GREENHOUSE_APPLY)
        rig.gateway.script(adapted_document())
        rig.service.adapt(1)
        offer = rig.offers.offers[0]

        read = reading.read(offer)
        _wait(driver)
        if read.status is DriverStatus.DRIVER_UNAVAILABLE:
            pytest.fail("no browser could be launched: install Edge or Chrome, or set the channel")
        assert read.status is DriverStatus.OK and read.stored, read
        stored = {c.label: c for c in rig.observed.rows[-1].form.controls}
        assert stored["Resume/CV *"].accept == ".pdf,.doc,.docx"  # the docx is accepted
        rig.answers.edit(1, QUESTION, ANSWER)
        rig.answers.edit(1, SHORT_QUESTION, SHORT_ANSWER)

        outcome = prefill.run(1)

    # Frozen first, in the same operation: version 1, its .docx in the upload root.
    [snapshot] = rig.snapshots.rows
    assert outcome.package_version == snapshot.package_version == 1
    assert Path(snapshot.docx_host_path).is_file()
    assert Path(snapshot.docx_host_path).is_relative_to(upload_root)
    # Typed from that snapshot alone, byte for byte.
    [plan] = mapped.plans
    values = {field.label: field.value for field in snapshot.field_list.fields}
    typed = {entry.label: entry.value for entry in plan.entries}
    assert typed["First Name *"] == values["First Name"] == "Alex"
    assert typed["Last Name *"] == values["Last Name"] == "Example"
    assert typed["Email *"] == values["Email"] == "alex@example.com"
    assert typed["Phone"] == values["Phone"]
    assert typed[f"{QUESTION} *"] == values[QUESTION] == ANSWER
    assert typed[SHORT_QUESTION] == values[SHORT_QUESTION] == SHORT_ANSWER
    assert typed["Resume/CV *"] == snapshot.docx_host_path
    # The driver set every planned control: the CV uploaded by its file name only.
    assert outcome.status is DriverStatus.OK and outcome.handed_over is True, outcome
    filled = {control.label: control for control in outcome.filled}
    assert set(filled) == set(typed)
    assert filled["Resume/CV *"].kind is FilledKind.FILE
    assert filled["Resume/CV *"].file_name == Path(snapshot.docx_host_path).name
    assert outcome.declined == () and outcome.not_attempted == ()
    skipped = {skip.label: skip.reason for skip in outcome.skipped}
    assert skipped["Cover Letter"] is PlanSkip.NOT_A_CV_FILE
    assert skipped["Salary expectation"] is PlanSkip.NO_VALUE
    assert skipped["Work arrangement"] is PlanSkip.NO_VALUE
    assert all(control.touched is False for control in outcome.submit_controls)
    assert outcome.submit_controls, "the submit controls were enumerated"
    _assert_no_value(outcome.model_dump(mode="json"), [ANSWER, SHORT_ANSWER])
    assert [o for _, o in rig.prefills.rows] == [outcome]
    assert rig.transitions.rows == []

    # Handed over: the window holds the one-window slot until it is closed.
    busy = driver.read_form(FormRequest(url=server.url(FIXTURE_PAGE)))
    assert busy.status is DriverStatus.DRIVER_BUSY
    assert server.sentinel_hits() == 0
    stop.close(timeout=30)
    _wait(driver)
    assert server.sentinel_hits() == 0


def test_one_press_reads_the_form_then_fills_it_and_never_sends(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer, upload_root: Path
) -> None:
    """Story 9.5: one press, one request: the read's window opens and closes, then the fill's
    window opens, is filled from the frozen snapshot and is handed over; one window at a time."""
    driver, stop = driven
    rig = _rig(upload_root)
    mapped = MappedDriver(driver, server.url(FIXTURE_PAGE))
    driving = FormDriving(mapped)
    reading = FieldReading(driving, rig.observed, rig.field_lists)
    find = ManualOfferService(rig.offers).get
    prefill = Prefill(
        find,
        rig.service.package,
        rig.field_lists,
        rig.observed,
        driving,
        rig.prefills,
        application=rig.applications.for_offer,
        file_hashes=lambda snapshot: rig.exporter.file_hashes(
            snapshot.offer_id, snapshot.package_version, snapshot.cv_document
        ),
    )
    flow = PrefillFlow(
        find,
        reading,
        prefill,
        rig.field_lists,
        rig.prefill_states.state,
        needs_drafting=rig.service.needs_drafting,
        start_answers=lambda offer: rig.generation.start(offer.id, scope="answers").job_id,
    )
    with rig.client:
        rig.add(apply_url=GREENHOUSE_APPLY)
        rig.gateway.script(adapted_document())
        rig.service.adapt(1)
        offer = rig.offers.offers[0]
        first = reading.read(offer)  # setup: the questions exist, so the user can answer them
        _wait(driver)
        if first.status is DriverStatus.DRIVER_UNAVAILABLE:
            pytest.fail("no browser could be launched: install Edge or Chrome, or set the channel")
        assert first.status is DriverStatus.OK and first.stored, first
        rig.answers.edit(1, QUESTION, ANSWER)
        rig.answers.edit(1, SHORT_QUESTION, SHORT_ANSWER)
        reads_before = len(rig.observed.rows)

        pressed = flow.press(1)

    # One press: the form was read again (stored), then filled from the frozen version 1.
    assert pressed.result is PressResult.FILLED, pressed
    assert pressed.read is not None and pressed.read.status is DriverStatus.OK
    assert len(rig.observed.rows) == reads_before + 1
    outcome = pressed.prefill
    assert outcome is not None and outcome.status is DriverStatus.OK, outcome
    assert outcome.handed_over is True and outcome.package_version == 1
    [plan] = mapped.plans
    typed = {entry.label: entry.value for entry in plan.entries}
    assert typed[f"{QUESTION} *"] == ANSWER and typed[SHORT_QUESTION] == SHORT_ANSWER
    assert rig.transitions.rows == []

    # One window at a time: the read's was closed; the fill's holds the slot until closed.
    busy = driver.read_form(FormRequest(url=server.url(FIXTURE_PAGE)))
    assert busy.status is DriverStatus.DRIVER_BUSY
    assert server.sentinel_hits() == 0
    stop.close(timeout=30)
    _wait(driver)
    assert server.sentinel_hits() == 0


def _assert_no_value(dumped: Any, values: list[str]) -> None:  # noqa: ANN401 - JSON
    text = str(dumped)
    for value in values:
        assert value not in text


def test_a_page_that_acts_mid_fill_leaves_every_unreached_field_listed(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    """Story 6.6: the 6.1 listener page submits itself once the fill moves on; the fill stops
    with ``page_acted`` and the outcome lists every planned field it never reached."""
    driver, stop = driven
    page = server.url("listener.html")
    form = driver.read_form(FormRequest(url=page))
    _wait(driver)
    if form.status is DriverStatus.DRIVER_UNAVAILABLE:
        pytest.fail("no browser could be launched: install Edge or Chrome, or set the channel")
    by_label = {control.label: control for control in form.controls}
    labels = ["Listened", "After", "Later", "Last"]
    entries = tuple(
        FillEntry(
            reference=by_label[label].reference,
            label=label,
            kind=by_label[label].kind,
            value=label.lower(),
        )
        for label in labels
    )
    planned = PrefillPlan(FillPlan(url=page, entries=entries), ())

    result = driver.fill_form(planned.plan)
    stop.close(timeout=30)
    _wait(driver)
    outcome = outcome_of(UUID(int=1), 1, planned, result, "2026-10-05T10:00:00.000Z")

    assert outcome.status is DriverStatus.PAGE_ACTED, result
    assert outcome.banner == FALLBACK_BANNERS[DriverStatus.PAGE_ACTED]
    assert outcome.banner is not None and outcome.banner.retry is False
    unreached = [item.label for item in outcome.not_attempted]
    assert {"Later", "Last"} <= set(unreached)
    reported = [
        *(item.label for item in outcome.filled),
        *(item.label for item in outcome.declined),
        *unreached,
    ]
    assert sorted(reported) == sorted(labels)  # each planned field exactly once
    assert outcome.empty_count == len(outcome.declined) + len(unreached)
    # Only the fixture's own script sent the form, at most once; the driver sent nothing.
    assert server.hits[SUBMITTED] <= 1
    assert server.hits[SUBMIT_EVENT] <= 1
