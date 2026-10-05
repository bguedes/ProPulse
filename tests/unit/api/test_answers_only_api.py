"""Story 9.2 through the routes: ``?scope=answers``, its refusals, and the stale path it ends."""

import argparse
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.offer_cli import add_offer_parser, run_offer
from propulse.domain.llm import LlmRole
from scripts.export_openapi import build_schema
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.answers import fields_of
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.observed import LEVER_APPLY, REAL_QUESTION
from tests.fixtures.package_rig import Rig

PAGE = {"X-ProPulse-Client": "page"}
GENERATE = "/api/offers/1/generate"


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


def _error(response: Any) -> tuple[int, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert body["ok"] is False and body["data"] is None
    return response.status_code, body["error"]["code"]


def _generated(rig: Rig) -> None:
    """A full job for Offer 1 run to its end; the model calls forgotten."""
    rig.gateway.script(adapted_document())
    assert rig.client.post(GENERATE).status_code == 202
    rig.drain()
    rig.gateway.calls.clear()


def _drafted(rig: Rig) -> list[list[str]]:
    return [
        fields_of(messages)
        for role, messages, *_ in rig.gateway.calls
        if role is LlmRole.ANSWER_DRAFTER
    ]


def _copy(rig: Rig) -> Any:  # noqa: ANN401 - an httpx response
    return TestClient(rig.client.app).post("/api/offers/1/package", headers=PAGE)


def test_a_form_read_then_regenerate_answers_ends_the_stale_refusal(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _generated(rig)
    adaptations = len(rig.adaptations.rows)
    before = [answer.field for answer in rig.drafts.rows[-1].answers]
    assert rig.client.post("/api/offers/1/form/read").status_code == 200
    assert _error(_copy(rig)) == (409, "answers_stale")
    assert rig.client.get("/api/offers/1/brief").json()["data"]["answers_stale"] is True

    response = rig.client.post(f"{GENERATE}?scope=answers")
    assert response.status_code == 202
    started = response.json()["data"]
    assert (started["created"], started["scope"]) == (True, "answers")
    rig.drain()

    view = rig.client.get(f"/api/jobs/{started['job_id']}").json()["data"]
    assert (view["scope"], view["status"], view["result"]) == ("answers", "finished", "ok")
    assert {event["stage"] for event in view["events"]} == {"answers"}
    assert LlmRole.CV_ADAPTER not in [call[0] for call in rig.gateway.calls]
    assert len(rig.adaptations.rows) == adaptations
    [drafted] = _drafted(rig)
    assert REAL_QUESTION in drafted
    assert not set(drafted) & set(before)  # the anticipated questions were not asked again
    assert rig.client.get("/api/offers/1/brief").json()["data"]["answers_stale"] is False
    assert _copy(rig).status_code == 200


def test_an_answers_job_without_an_adaptation_is_refused(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    assert _error(rig.client.post(f"{GENERATE}?scope=answers")) == (409, "not_adapted")
    assert rig.jobs.jobs == {}


@pytest.mark.parametrize(
    "query", ["?scope=bogus", "?scope=answers&force=true", "?scope=", "?scope=ANSWERSX"]
)
def test_a_bad_scope_is_refused(rig: Rig, query: str) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _generated(rig)
    jobs = dict(rig.jobs.jobs)

    assert _error(rig.client.post(f"{GENERATE}{query}")) == (422, "invalid_input")
    assert rig.jobs.jobs == jobs


def test_a_start_while_a_job_runs_answers_that_job_with_its_scope(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    full = rig.client.post(GENERATE).json()["data"]

    joined = rig.client.post(f"{GENERATE}?scope=answers").json()["data"]

    assert (joined["job_id"], joined["created"], joined["scope"]) == (full["job_id"], False, "full")
    rig.drain()


def test_the_schema_types_the_scope() -> None:
    schema = build_schema()
    parameters = schema["paths"]["/api/offers/{ref}/generate"]["post"]["parameters"]
    assert "scope" in [parameter["name"] for parameter in parameters]
    components = schema["components"]["schemas"]
    for name in ("JobStarted", "JobView", "OfferJob"):
        assert "scope" in components[name]["properties"], name
    assert "answers_stale" in components["BriefView"]["properties"]
    assert "question_changed" in components["AnswerView"]["properties"]


def test_a_draft_of_another_adaptation_is_stale_on_the_brief_as_on_copy(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _generated(rig)
    assert rig.client.get("/api/offers/1/brief").json()["data"]["answers_stale"] is False
    offer = rig.offers.offers[0]
    adaptation = rig.adaptations.rows[-1]
    other = adaptation.cv_document.model_copy(update={"summary": ("Adapted again, alone.",)})
    rig.adaptations.rows = [
        *rig.adaptations.rows,
        adaptation.model_copy(update={"run_key": "9" * 16, "cv_document": other}),
    ]
    assert rig.drafting.cache_key(offer) != rig.drafts.rows[-1].cache_key

    brief = rig.client.get("/api/offers/1/brief").json()["data"]

    assert brief["answers_stale"] is True
    assert _error(_copy(rig)) == (409, "answers_stale")


def test_an_edit_records_the_question_budget(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _generated(rig)
    field = rig.drafts.rows[-1].answers[0]

    response = rig.client.put(
        f"/api/offers/1/answers/{field.field}",
        json={"text": "Mine."},
        headers={"X-ProPulse-Client": "app"},
    )

    assert response.status_code == 200, response.text
    [edit] = rig.edits.rows.values()
    assert edit.char_budget == field.char_budget


def _cli(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_offer_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(argv)


def _out(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if not line.startswith("{")]


def test_offer_adapt_answers_only_redoes_the_answers_alone(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _generated(rig)
    assert rig.client.post("/api/offers/1/form/read").status_code == 200
    capsys.readouterr()

    code = run_offer(_cli(["offer", "adapt", "1", "--answers-only"]), rig.cli)

    assert code == 0
    lines = _out(capsys)
    assert lines[0].startswith("job ") and lines[0].endswith(" started")
    assert "Adapting CV for Offer #1" not in lines
    assert re.fullmatch(r"Offer #1 answers regenerated: \d+ drafted, \d+ kept", lines[-2])
    assert lines[-1].startswith("open ")
    assert LlmRole.CV_ADAPTER not in [call[0] for call in rig.gateway.calls]


def test_offer_adapt_answers_only_says_when_it_joined_a_full_job(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    assert rig.client.post(GENERATE).status_code == 202
    capsys.readouterr()

    run_offer(_cli(["offer", "adapt", "1", "--answers-only"]), rig.cli)

    out = capsys.readouterr().out
    assert "a full generation is already running for Offer #1: the CV will be redone too" in out


def test_answers_only_and_force_cannot_be_combined() -> None:
    with pytest.raises(SystemExit):
        _cli(["offer", "adapt", "1", "--answers-only", "--force"])


def test_the_adapt_help_names_answers_only(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _cli(["offer", "adapt", "--help"])

    out = capsys.readouterr().out
    assert "--answers-only" in out and "keeping the adapted" in " ".join(out.split())
