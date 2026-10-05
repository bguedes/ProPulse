"""Story 6.4 on the routes: the read on request, its refusal, and every surface showing the
observed list once it is stored, with no browser opened by a read of the Offer or its Brief."""

from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.domain.answers import DraftedAnswer, NewAnswerDraft
from propulse.domain.ats import AtsTarget, FieldKind
from propulse.domain.driver import (
    BROWSER_REMEDY,
    CLIPBOARD_FALLBACK,
    FALLBACK_BANNERS,
    ControlKind,
    DriverStatus,
    ObservedControl,
    ObservedForm,
    WallMarker,
)
from propulse.pipeline.manual_offer import ManualOfferService
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.observed import (
    LEVER_APPLY,
    LEVER_SAME_FORM,
    REAL_QUESTION,
    REAL_SHORT_QUESTION,
    observed_form,
)
from tests.fixtures.package_rig import CLI, GREEN, Rig

READ = "/api/offers/{n}/form/read"
PAGE = {"X-ProPulse-Client": "page"}
APP = {"X-ProPulse-Client": "app"}


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _read(rig: Rig, number: int = 1) -> Any:  # noqa: ANN401 - an httpx response
    return rig.client.post(READ.format(n=number))


def test_a_readable_offer_is_read_and_its_observed_list_answered(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    response = _read(rig)

    body = response.json()
    assert response.status_code == 200 and body["ok"] is True
    assert body["data"]["status"] == "ok"
    field_list = body["data"]["field_list"]
    assert field_list["source"] == "observed"
    assert field_list["observed_host"] == "jobs.lever.co"
    assert REAL_QUESTION in [field["label"] for field in field_list["fields"]]
    assert [request.url for request in rig.driver.reads] == [LEVER_APPLY]


@pytest.mark.parametrize(
    ("apply_url", "reason", "board"),
    [
        (None, "no_apply_url", None),
        ("https://www.linkedin.com/jobs/view/42", "job_board", "linkedin.com"),
        ("https://careers.example.com/jobs/42", "not_allowlisted", None),
    ],
)
def test_an_unreadable_offer_is_a_conflict_and_calls_nothing(
    rig: Rig, apply_url: str | None, reason: str, board: str | None
) -> None:
    rig.add(apply_url=apply_url)

    response = _read(rig)

    body = response.json()
    assert response.status_code == 409
    assert body["ok"] is False and body["error"]["code"] == "form_not_readable"
    assert body["meta"] == {"reason": reason, "board": board}
    assert rig.driver.reads == []


@pytest.mark.parametrize(
    "status",
    [DriverStatus.LOGIN_REQUIRED, DriverStatus.DRIVER_BUSY, DriverStatus.CAPTCHA],
)
def test_a_stop_is_still_an_answer_and_keeps_the_anticipated_list(
    rig: Rig, status: DriverStatus
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.driver.form = observed_form(status=status)

    body = _read(rig).json()

    assert body["ok"] is True
    assert body["data"]["status"] == status.value
    assert body["data"]["field_list"]["source"] == "anticipated"
    assert rig.observed.rows == []


def test_the_route_requires_the_client_header(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    response = TestClient(rig.client.app).post(READ.format(n=1))

    assert response.status_code == 403
    assert rig.driver.reads == []


def test_a_malformed_or_unknown_ref_is_refused(rig: Rig) -> None:
    assert _read_path(rig, "abc").status_code == 422
    assert _read_path(rig, "99").status_code == 404
    assert rig.driver.reads == []


def _read_path(rig: Rig, ref: str) -> Any:  # noqa: ANN401
    return rig.client.post(f"/api/offers/{ref}/form/read")


def test_reading_the_offer_and_its_brief_opens_no_browser(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    detail = rig.client.get("/api/offers/1").json()["data"]
    brief = rig.client.get("/api/offers/1/brief").json()["data"]

    assert rig.driver.reads == []
    assert detail["field_list"]["source"] == "anticipated"
    assert detail["form_readability"] == {"readable": True, "reason": None, "board": None}
    assert brief["form_readability"] == {"readable": True, "reason": None, "board": None}
    assert brief["field_list"]["source"] == "anticipated"


def test_once_read_every_surface_shows_the_observed_list(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.add("Second", apply_url=LEVER_SAME_FORM)
    _read(rig)

    for number in (1, 2):
        detail = rig.client.get(f"/api/offers/{number}").json()["data"]
        brief = rig.client.get(f"/api/offers/{number}/brief").json()["data"]
        for shown in (detail["field_list"], brief["field_list"]):
            assert shown["source"] == "observed"
            assert {field["confidence"] for field in shown["fields"]} == {"observed"}
    assert len(rig.driver.reads) == 1


def test_the_job_board_reason_reaches_the_detail(rig: Rig) -> None:
    rig.add(apply_url="https://www.linkedin.com/jobs/view/42")
    detail = rig.client.get("/api/offers/1").json()["data"]
    assert detail["form_readability"] == {
        "readable": False,
        "reason": "job_board",
        "board": "linkedin.com",
    }


def test_a_draft_made_before_the_read_is_stale_and_copy_package_refuses_it(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    offer = rig.offers.offers[0]
    key = rig.drafting.cache_key(offer)
    rig.drafts.add(
        NewAnswerDraft(
            run_key=key,
            cache_key=key,
            offer_id=offer.id,
            target_language="fr",
            prompt_version="p",
            answers=(
                DraftedAnswer(
                    field="Additional information", text="Pour le RAG.", char_budget=2000
                ),
            ),
        )
    )
    assert rig.drafting.cache_key(offer) == key

    _read(rig)

    assert rig.drafting.cache_key(offer) != key
    views = rig.client.get("/api/offers/1").json()["data"]["answers"]
    asked = {view["field"]: view for view in views}
    assert REAL_QUESTION in asked
    response = TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)
    assert (response.status_code, response.json()["error"]["code"]) == (409, "answers_stale")


# ------------------------------------------------------------------ review folds (6.4)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _with_files() -> ObservedForm:
    return observed_form(
        controls=(
            *observed_form().controls,
            ObservedControl(reference="input|id|resume", label="Resume/CV", kind=ControlKind.FILE),
            ObservedControl(
                reference="input|id|letter", label="Cover Letter", kind=ControlKind.FILE
            ),
        )
    )


def test_the_answer_says_whether_the_read_was_stored(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    first = _read(rig).json()["data"]
    again = _read(rig).json()["data"]
    rig.driver.form = observed_form(truncated=True)
    kept = _read(rig).json()["data"]

    assert (first["stored"], first["note"]) == (True, "questions_changed")
    assert (again["stored"], again["note"]) == (True, None)
    assert (kept["stored"], kept["note"], kept["field_list"]["source"]) == (
        False,
        "not_kept",
        "observed",
    )


def test_a_write_failure_is_named_and_not_a_failed_read(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.observed.fail_add = True

    body = _read(rig).json()

    assert body["ok"] is True
    assert (body["data"]["status"], body["data"]["stored"], body["data"]["note"]) == (
        "ok",
        False,
        "store_failed",
    )


class _BrokenValues:
    def fill(self, offer_id: object, target: AtsTarget) -> AtsTarget:
        raise RuntimeError("the CV could not be read")


def test_a_fill_failure_after_a_stored_read_answers_the_list_unfilled(
    rig: Rig, sink: RecordingSink
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    app = create_app(
        lambda: GREEN,
        offers=ManualOfferService(rig.offers),
        field_lists=rig.field_lists,
        form_reader=rig.reader,
        field_values=_BrokenValues(),
        ttl=0,
    )

    body = TestClient(app, headers=CLI).post(READ.format(n=1)).json()

    assert body["ok"] is True
    assert (body["data"]["status"], body["data"]["stored"]) == ("ok", True)
    assert body["data"]["field_list"]["source"] == "observed"
    assert all(field["value"] == "" for field in body["data"]["field_list"]["fields"])
    assert "the CV could not be read" not in sink.dumps()


def test_a_fresh_draft_on_the_observed_list_is_packaged_against_it(
    rig: Rig, sink: RecordingSink
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.driver.form = _with_files()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    _read(rig)
    offer = rig.offers.offers[0]
    target = rig.field_lists.current(offer)
    questions = [f for f in target.fields if f.kind is FieldKind.OPEN_QUESTION]
    key = rig.drafting.cache_key(offer)
    rig.drafts.add(
        NewAnswerDraft(
            run_key=key,
            cache_key=key,
            offer_id=offer.id,
            target_language="fr",
            prompt_version="p",
            answers=tuple(
                DraftedAnswer(field=f.label, text="Un système RAG.", char_budget=f.char_budget)
                for f in questions
            ),
        )
    )

    response = TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)

    assert response.status_code == 200, response.json()
    snapshot = rig.snapshots.rows[-1]
    assert snapshot.field_list.source == "observed"
    assert [a.field for a in snapshot.answers] == [REAL_QUESTION, REAL_SHORT_QUESTION]
    values = {field.label: field.value for field in snapshot.field_list.fields}
    assert values["Cover Letter"] == ""
    assert values["Resume/CV"] == snapshot.docx_host_path
    [frozen] = sink.by_event("package.frozen")
    assert frozen.payload["answers_dropped"] == 0
    block = response.json()["data"]["block"]
    lines = block.splitlines()
    after = lines[lines.index("--- Cover Letter ---") + 1]
    assert after == "" or after.startswith("---")
    assert lines[lines.index("--- Resume/CV ---") + 1] == snapshot.docx_host_path


def test_an_edit_and_a_clear_of_an_observed_question(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _read(rig)
    path = f"/api/offers/1/answers/{quote(REAL_QUESTION, safe='')}"

    edited = rig.client.put(path, json={"text": "Mon texte."}, headers=APP)
    cleared = rig.client.delete(path, headers=APP)

    assert edited.status_code == 200
    view = edited.json()["data"]
    assert (view["field"], view["asked"], view["char_budget"], view["text"]) == (
        REAL_QUESTION,
        True,
        1000,
        "Mon texte.",
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["edited"] is False


def test_an_edit_follows_its_question_when_a_reread_moves_the_label(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _read(rig)
    path = f"/api/offers/1/answers/{quote(REAL_QUESTION, safe='')}"
    assert rig.client.put(path, json={"text": "Mon texte."}, headers=APP).status_code == 200
    moved = "Describe an AI system you shipped"
    rig.driver.form = observed_form(
        controls=tuple(
            c.model_copy(update={"label": moved}) if c.reference == "textarea|id|q1" else c
            for c in observed_form().controls
        )
    )

    note = _read(rig).json()["data"]["note"]

    assert note == "questions_changed"
    views = {v["field"]: v for v in rig.client.get("/api/offers/1").json()["data"]["answers"]}
    assert views[moved]["text"] == "Mon texte." and views[moved]["asked"] is True
    assert REAL_QUESTION not in views


@pytest.mark.parametrize("status", sorted(CLIPBOARD_FALLBACK))
def test_a_stop_carries_the_servers_banner_and_no_english_remedy(
    rig: Rig, status: DriverStatus
) -> None:
    """Story 6.6: the server classifies each stop; the Brief only renders it."""
    rig.add(apply_url=LEVER_APPLY)
    unavailable = status is DriverStatus.DRIVER_UNAVAILABLE
    walled = status is DriverStatus.LOGIN_REQUIRED
    rig.driver.form = ObservedForm(
        host="jobs.lever.co",
        status=status,
        remedy=BROWSER_REMEDY if unavailable else None,
        refused_as="linkedin.com" if status is DriverStatus.JOB_BOARD_REFUSED else None,
        wall_markers=(WallMarker.PASSWORD_FIELD,) if walled else (),
    )

    response = _read(rig)

    data = response.json()["data"]
    assert data["banner"] == FALLBACK_BANNERS[status].model_dump(mode="json")
    assert data["remedy_code"] == ("browser_missing" if unavailable else None)
    assert data["wall_markers"] == (["password_field"] if walled else [])
    assert data["refused_as"] == (
        "linkedin.com" if status is DriverStatus.JOB_BOARD_REFUSED else None
    )
    assert data["empty_count"] == 0
    assert BROWSER_REMEDY not in response.text


def test_an_ok_read_has_no_banner(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    data = _read(rig).json()["data"]

    assert data["banner"] is None and data["remedy_code"] is None


def test_a_reads_banner_must_be_its_status_and_it_types_nothing() -> None:
    from propulse.api.form_reading import FormRead
    from propulse.domain.ats import anticipate

    target = anticipate(LEVER_APPLY)
    banner = FALLBACK_BANNERS[DriverStatus.CAPTCHA]
    FormRead(status=DriverStatus.CAPTCHA, field_list=target, stored=False, banner=banner)
    with pytest.raises(ValueError, match="banner"):
        FormRead(status=DriverStatus.OK, field_list=target, stored=False, banner=banner)
    with pytest.raises(ValueError, match="banner"):
        FormRead(status=DriverStatus.CAPTCHA, field_list=target, stored=False)
    with pytest.raises(ValueError, match="types nothing"):
        FormRead(status=DriverStatus.OK, field_list=target, stored=False, empty_count=1)
