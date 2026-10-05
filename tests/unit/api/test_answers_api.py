"""The drafted answers on the Offer detail, and the user's edits of them (story 3.8)."""

from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import pytest

from propulse import observability
from propulse.api.answers import ANSWER_FIELD_NOT_FOUND, MAX_ANSWER_BODY_BYTES
from propulse.domain.answers import MAX_EDIT_LENGTH
from propulse.domain.llm import LlmRole
from propulse.pipeline.answer_book import (
    CLEARED_EVENT,
    EDITED_EVENT,
    READ_BACK_FAILED_EVENT,
)
from tests.fixtures.adaptation import adapted_document, score_in
from tests.fixtures.answers import ANSWER_MARKER, FR_TEXT
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import Rig

APP = {"X-ProPulse-Client": "app"}
MOTIVATION = "Cover letter / motivation"
WHY = "Why this role"
GREENHOUSE = "https://boards.greenhouse.io/example/jobs/1"
MINE = "Mon propre texte, écrit à la main."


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


def _path(field: str, ref: str = "1") -> str:
    return f"/api/offers/{ref}/answers/{quote(field, safe='')}"


def _generate(rig: Rig, *, force: bool = False) -> None:
    rig.gateway.script(adapted_document())
    path = "/api/offers/1/generate" + ("?force=true" if force else "")
    assert rig.client.post(path).status_code == 202
    rig.drain()


def _answers(rig: Rig) -> Any:  # noqa: ANN401 - the JSON list, or None
    response = rig.client.get("/api/offers/1")
    assert response.status_code == 200
    return response.json()["data"]["answers"]


def _put(rig: Rig, field: str, text: str, ref: str = "1") -> Any:  # noqa: ANN401 - a response
    return rig.client.put(_path(field, ref), json={"text": text}, headers=APP)


def test_the_detail_answers_null_before_any_draft(rig: Rig) -> None:
    rig.add()

    assert _answers(rig) is None


def test_a_job_drafts_the_answers_the_detail_then_carries(rig: Rig) -> None:
    rig.add()

    _generate(rig)

    answers = _answers(rig)
    assert [item["field"] for item in answers] == [MOTIVATION, WHY]
    first = answers[0]
    assert first == {
        "field": MOTIVATION,
        "char_budget": 2000,
        "draft": FR_TEXT,
        "edited": False,
        "text": FR_TEXT,
        "over_budget": False,
        "tone_violations": [],
        "language_mismatch": None,
        "draft_changed": False,
        "invented_claims": [],
        "claim_check": "passed",
        "asked": True,
        "stale": False,
        "question_changed": False,
    }


def test_the_list_leaves_the_answers_out(rig: Rig) -> None:
    rig.add()
    _generate(rig)

    [item] = rig.client.get("/api/offers").json()["data"]

    assert "answers" not in item


def test_an_edit_wins_over_the_draft_and_counts_its_budget(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    _generate(rig)
    calls = len(rig.gateway.calls)

    response = _put(rig, WHY, "x" * 501)

    assert response.status_code == 200, response.text
    view = response.json()["data"]
    assert (view["edited"], view["text"], view["draft"]) == (True, "x" * 501, FR_TEXT)
    assert view["over_budget"] and not view["draft_changed"]
    assert _answers(rig)[1] == view
    assert len(rig.gateway.calls) == calls  # editing never calls a model
    [entry] = sink.by_event(EDITED_EVENT)
    assert (entry.actor, entry.payload) == ("bruno", {"field_index": 1, "length": 501})
    assert "x" * 501 not in sink.dumps() and WHY not in sink.dumps()


def test_a_second_edit_overwrites_the_first(rig: Rig) -> None:
    rig.add()
    _generate(rig)

    _put(rig, MOTIVATION, "first")
    _put(rig, MOTIVATION, MINE)

    assert _answers(rig)[0]["text"] == MINE
    assert len(rig.edits.rows) == 1


def test_an_edit_before_any_draft_is_answered(rig: Rig) -> None:
    rig.add()

    view = _put(rig, WHY, MINE).json()["data"]

    assert (view["draft"], view["text"], view["edited"]) == (None, MINE, True)
    answers = _answers(rig)
    assert [item["edited"] for item in answers] == [False, True]
    assert answers[0]["text"] == ""


def test_a_regeneration_keeps_the_edit_and_says_the_draft_changed(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    _put(rig, MOTIVATION, MINE)

    _generate(rig, force=True)

    first, second = _answers(rig)
    assert (first["edited"], first["text"], first["draft_changed"]) == (True, MINE, True)
    assert (second["edited"], second["draft_changed"]) == (False, False)


def test_clearing_an_edit_shows_the_draft_again(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    _generate(rig)
    _put(rig, MOTIVATION, MINE)

    response = rig.client.delete(_path(MOTIVATION), headers=APP)

    assert response.status_code == 200
    view = response.json()["data"]
    assert (view["edited"], view["text"]) == (False, FR_TEXT)
    again = rig.client.delete(_path(MOTIVATION), headers=APP).json()["data"]
    assert again == view
    removed = [entry.payload for entry in sink.by_event(CLEARED_EVENT)]
    assert removed == [
        {"field_index": 0, "removed": True},
        {"field_index": 0, "removed": False},
    ]


def test_clearing_the_only_edit_before_any_draft_answers_an_empty_view(rig: Rig) -> None:
    rig.add()
    _put(rig, WHY, MINE)

    view = rig.client.delete(_path(WHY), headers=APP).json()["data"]

    assert (view["field"], view["char_budget"], view["text"], view["edited"]) == (
        WHY,
        500,
        "",
        False,
    )
    assert _answers(rig) is None


@pytest.mark.parametrize("method", ["put", "delete"])
def test_an_unknown_field_is_404(rig: Rig, method: str) -> None:
    rig.add()

    response = rig.client.request(
        method.upper(), _path("Why do you want to work here?"), json={"text": "x"}, headers=APP
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == ANSWER_FIELD_NOT_FOUND


def test_an_unknown_offer_is_404_and_a_bad_ref_422(rig: Rig) -> None:
    assert _put(rig, WHY, "x", ref="9").json()["error"]["code"] == "offer_not_found"
    bad = _put(rig, WHY, "x", ref="abc")
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "invalid_input")
    cleared = rig.client.delete(_path(WHY, "abc"), headers=APP)
    assert cleared.status_code == 422


def test_an_offer_without_an_application_is_409(rig: Rig) -> None:
    rig.add(hydration="snippet_only")

    response = _put(rig, WHY, "x")

    assert (response.status_code, response.json()["error"]["code"]) == (409, "offer_not_hydrated")


@pytest.mark.parametrize(
    "body",
    [
        b'{"text": 1}',
        b'{"text": "x", "extra": 1}',
        b"not json",
        ('{"text": "' + "x" * (MAX_EDIT_LENGTH + 1) + '"}').encode(),
        b"x" * (MAX_ANSWER_BODY_BYTES + 1),
    ],
    ids=["not-a-string", "extra-key", "not-json", "text-too-long", "body-too-large"],
)
def test_a_bad_body_is_422(rig: Rig, body: bytes) -> None:
    rig.add()

    response = rig.client.put(_path(WHY), content=body, headers=APP)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_input")


def test_the_longest_edit_is_accepted(rig: Rig) -> None:
    rig.add()

    assert _put(rig, WHY, "é" * MAX_EDIT_LENGTH).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"X-ProPulse-Client": "cli"}])
def test_the_edit_routes_require_the_app_client(rig: Rig, headers: dict[str, str]) -> None:
    rig.add()
    rig.client.headers.clear()

    put = rig.client.put(_path(WHY), json={"text": "x"}, headers=headers)
    delete = rig.client.delete(_path(WHY), headers=headers)

    assert (put.status_code, delete.status_code) == (403, 403)
    assert rig.edits.rows == {}


def test_a_cross_site_edit_is_refused(rig: Rig) -> None:
    rig.add()

    response = rig.client.put(
        _path(WHY), json={"text": "x"}, headers={**APP, "Sec-Fetch-Site": "cross-site"}
    )

    assert response.status_code == 403


def test_an_unreadable_answers_store_leaves_the_detail_up(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    _generate(rig)
    rig.drafts.fail = True

    assert _answers(rig) is None
    [entry] = sink.by_event("api.request_failed")
    assert (entry.status, entry.payload) == ("answers_failed", {"error_type": "StoreError"})
    assert ANSWER_MARKER not in sink.dumps()


def test_the_drafter_is_the_answers_role(rig: Rig) -> None:
    rig.add()

    _generate(rig)

    assert LlmRole.ANSWER_DRAFTER in rig.gateway.roles()


def test_a_blank_edit_is_422(rig: Rig) -> None:
    rig.add()

    response = _put(rig, WHY, "  \n\t ")

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_input")
    assert rig.edits.rows == {}


def _move_to_greenhouse(rig: Rig) -> None:
    [offer] = rig.offers.offers
    rig.offers.offers = [offer.model_copy(update={"apply_url": GREENHOUSE})]


def test_an_edit_of_a_field_no_longer_asked_is_shown_and_can_be_cleared(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    _put(rig, WHY, MINE)
    _move_to_greenhouse(rig)

    answers = _answers(rig)

    assert [(item["field"], item["asked"]) for item in answers] == [
        ("Cover letter", True),
        ("Why do you want to work here?", True),
        (WHY, False),
    ]
    assert answers[2]["text"] == MINE
    assert all(item["stale"] for item in answers)  # drafted for the generic questions
    assert _put(rig, WHY, "again").status_code == 404  # no longer asked: not editable
    cleared = rig.client.delete(_path(WHY), headers=APP)
    assert cleared.status_code == 200
    assert (cleared.json()["data"]["field"], cleared.json()["data"]["edited"]) == (WHY, False)
    assert [item["field"] for item in _answers(rig)] == [
        "Cover letter",
        "Why do you want to work here?",
    ]
    assert rig.client.delete(_path(WHY), headers=APP).status_code == 404


def test_a_draft_for_another_language_is_stale(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    [offer] = rig.offers.offers
    rig.scores.add(score_in(offer, "en"))

    assert {item["stale"] for item in _answers(rig)} == {True}


@pytest.mark.parametrize("method", ["put", "delete"])
def test_an_edits_store_failure_is_500(rig: Rig, method: str) -> None:
    rig.add()
    rig.edits.fail = True

    response = rig.client.request(method.upper(), _path(WHY), json={"text": "x"}, headers=APP)

    assert (response.status_code, response.json()["error"]["code"]) == (500, "store_unavailable")


@pytest.mark.parametrize("broken", ["edits", "applications"])
def test_an_unreadable_edit_leaves_the_answers_null(
    rig: Rig, sink: RecordingSink, broken: str
) -> None:
    rig.add()
    _generate(rig)
    getattr(rig, broken).fail = True

    assert _answers(rig) is None
    [entry] = sink.by_event("api.request_failed")
    assert entry.status == "answers_failed"


def test_an_unexpected_answers_error_leaves_the_detail_up(
    rig: Rig, sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add()

    def broken(offer: object, resolved: object = None) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(rig.answers, "views", broken)

    assert _answers(rig) is None
    [entry] = sink.by_event("api.request_failed")
    assert entry.payload == {"error_type": "RuntimeError"}
    assert "secret detail" not in sink.dumps()


def test_a_failed_read_back_answers_the_written_edit(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    _generate(rig)
    rig.drafts.fail = True

    response = _put(rig, WHY, "x" * 501)

    assert response.status_code == 200
    view = response.json()["data"]
    assert (view["field"], view["text"], view["edited"], view["over_budget"]) == (
        WHY,
        "x" * 501,
        True,
        True,
    )
    [entry] = sink.by_event(READ_BACK_FAILED_EVENT)
    assert entry.payload == {"error_type": "StoreError"}


def test_a_failed_read_back_after_a_clear_is_500(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    _put(rig, WHY, MINE)
    rig.drafts.fail = True

    response = rig.client.delete(_path(WHY), headers=APP)

    assert response.status_code == 500
    assert rig.edits.rows == {}
