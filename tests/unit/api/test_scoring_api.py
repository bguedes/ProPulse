"""The scoring surfaces: the default queue, the score route, the criteria routes, CLI, client."""

import argparse
import io
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import main as entry
from propulse import observability
from propulse.api.app import create_app
from propulse.api.criteria_cli import add_criteria_parser, run_criteria
from propulse.api.offer_cli import add_offer_parser, run_offer, score_timeout
from propulse.api.offer_client import OfferApiError, OfferClient, score_read_timeout
from propulse.config.models import ImportBudgetError, call_budget, load_model_config
from propulse.domain.llm import LlmRole
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.scoring import OfferScore
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.resolution import ResolutionWorker
from propulse.pipeline.results import ScoreResult, StageResult
from propulse.pipeline.stages.score import ScoreStage
from propulse.ports.errors import CriteriaMissing, NoCvImported, StoreUnavailable
from tests.fixtures.cv.fakes import FakeGateway, MemoryInputs, RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import REGISTRY
from tests.fixtures.scoring import (
    CRITERIA,
    NOW,
    MemoryCriteria,
    MemoryLedger,
    MemoryScores,
    criteria_version,
    cv_version,
    new_score,
)

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
TEXT = "PROPULSE-OFFER-TEXT: we are hiring."
TOML = b"""
locations = ["Paris region"]
work_arrangements = ["hybrid"]
working_languages = ["en", "fr"]
seniority = "senior"
"""


class Scorer:
    """Scores with ``scores_by_no`` (display_no -> Score), or answers ``status`` / raises."""

    def __init__(self, scores: MemoryScores) -> None:
        self.scores = scores
        self.by_no: dict[int, int] = {}
        self.languages: dict[int, tuple[str, ...]] = {}
        self.status = "ok"
        self.error: Exception | None = None

    def __call__(self, offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        if self.error is not None:
            raise self.error
        if self.status != "ok":
            return ScoreResult(status=self.status, reason="the SCORER model refused")  # type: ignore[arg-type]
        new = new_score(offer.id, score=self.by_no.get(offer.display_no, 80), text=offer)
        languages = self.languages.get(offer.display_no, new.required_languages)
        stored = self.scores.add(new.model_copy(update={"required_languages": languages}))
        return StageResult(status="ok", artifact=stored)


class Rig:
    def __init__(self) -> None:
        self.offers = MemoryOffers()
        self.scores = MemoryScores()
        self.criteria = MemoryCriteria()
        self.scorer = Scorer(self.scores)
        self.scoring = OfferScoring(
            self.offers,
            self.scores,
            self.criteria,
            self.scorer,
            threshold=50,
            clock=lambda: NOW,
        )
        app = create_app(
            lambda: GREEN,
            offers=ManualOfferService(self.offers),
            scoring=self.scoring,
            criteria=self.scoring,
            ttl=0,
        )
        self.client = TestClient(app, headers=CLI)

    def add(self, number: int) -> dict[str, Any]:
        body = {
            "url": f"https://example.com/{number}",
            "title": f"Architect {number}",
            "company": "Corp",
            "text": TEXT,
        }
        response = self.client.post("/api/offers", json=body)
        data: dict[str, Any] = response.json()["data"]["offer"]
        return data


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


def test_an_added_offer_is_unscored_and_not_aging(rig: Rig) -> None:
    data = rig.add(1)

    assert data["is_aging"] is False
    assert "score" not in data and "rationale" not in data


def test_score_now_then_the_default_queue_and_all(rig: Rig) -> None:
    for number in (1, 2, 3):
        rig.add(number)
    rig.scorer.by_no = {1: 40, 2: 92}
    for number in (1, 2):
        response = rig.client.post(f"/api/offers/{number}/score")
        assert response.status_code == 200
    scored = response.json()["data"]

    listing = rig.client.get("/api/offers").json()
    queued = listing["data"]
    everything = rig.client.get("/api/offers?all=true").json()["data"]

    assert scored["status"] == "ok" and scored["cache_hit"] is False
    assert scored["offer"]["score"] == 92 and scored["offer"]["score_band"] == "high"
    assert scored["offer"]["rationale"].startswith("PROPULSE-RATIONALE")
    assert [(item["display_no"], item.get("score")) for item in queued] == [(2, 92), (3, None)]
    assert listing["meta"] == {"hidden": 1, "chrome_hidden": 0}
    assert [item["display_no"] for item in everything] == [2, 1, 3]
    assert rig.client.get("/api/offers/2").json()["data"]["score_band"] == "high"


def _digest_card(rig: Rig, number: int) -> Offer:
    """A LinkedIn digest card as the watcher stores it: title, company, place, nothing else."""
    fields = (f"Architecte IA {number}", "Thales", "Paris")
    return rig.offers.add(
        RawOffer(
            source=LINKEDIN_SOURCE,
            native_id=str(4000 + number),
            title=fields[0],
            company=fields[1],
            location=fields[2],
            listing_url=f"https://www.linkedin.com/jobs/view/{4000 + number}",
            snippet=" · ".join(fields),
        ),
        hydration="snippet_only",
        description=None,
    ).offer


def test_a_thin_offer_carries_the_flag_no_stale_score_and_stays_in_the_default_list(
    rig: Rig,
) -> None:
    rig.add(1)
    rig.scorer.by_no = {1: 40}
    rig.client.post("/api/offers/1/score")  # below the threshold: hidden
    card = _digest_card(rig, 2)
    rig.scores.add(new_score(card.id, score=25))  # a guess on a title, from before QF-2

    listing = rig.client.get("/api/offers").json()
    detail = rig.client.get("/api/offers/2").json()["data"]

    [thin] = listing["data"]
    assert thin["display_no"] == 2
    assert thin["insufficient_text"] is True
    assert "score" not in thin and "score_band" not in thin and "rationale" not in thin
    # only the scored Offer below the threshold
    assert listing["meta"] == {"hidden": 1, "chrome_hidden": 0}
    assert detail["insufficient_text"] is True and "score" not in detail
    everything = rig.client.get("/api/offers?all=true").json()["data"]
    assert {item["display_no"]: item["insufficient_text"] for item in everything} == {
        1: False,
        2: True,
    }
    assert [row.score for row in rig.scores.rows if row.offer_id == card.id] == [25]  # kept


def test_scoring_a_thin_offer_now_answers_skipped(rig: Rig) -> None:
    _digest_card(rig, 1)
    rig.scorer.status = "skipped"

    response = rig.client.post("/api/offers/1/score")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "skipped" and data["cache_hit"] is False
    assert data["offer"]["insufficient_text"] is True and "score" not in data["offer"]


@pytest.mark.parametrize(
    ("error", "status", "code", "fragment"),
    [
        (CriteriaMissing(), 409, "criteria_missing", "companion criteria set"),
        (NoCvImported("run cv import"), 409, "no_cv_imported", "cv import"),
        (StoreUnavailable("SELECT secret"), 500, "store_unavailable", "encrypted store"),
    ],
)
def test_score_refusals(rig: Rig, error: Exception, status: int, code: str, fragment: str) -> None:
    rig.add(1)
    rig.scorer.error = error

    response = rig.client.post("/api/offers/1/score")

    assert response.status_code == status
    body = response.json()
    assert body["error"]["code"] == code
    assert fragment in body["error"]["message"]
    assert "secret" not in response.text


@pytest.mark.parametrize(
    ("status", "code"), [("degraded", "cost_cap_exceeded"), ("failed", "scoring_failed")]
)
def test_a_held_back_or_failed_run_is_503(rig: Rig, status: str, code: str) -> None:
    rig.add(1)
    rig.scorer.status = status

    response = rig.client.post("/api/offers/1/score?force=true")

    assert response.status_code == 503
    assert response.json()["error"] == {"code": code, "message": "the SCORER model refused"}


def test_score_needs_the_cli_header_and_a_good_ref(rig: Rig) -> None:
    rig.add(1)
    bare = TestClient(rig.client.app)

    assert bare.post("/api/offers/1/score").status_code == 403
    assert rig.client.post("/api/offers/x/score").status_code == 422
    assert rig.client.post("/api/offers/9/score").json()["error"]["code"] == "offer_not_found"


def test_criteria_routes(rig: Rig) -> None:
    missing = rig.client.get("/api/criteria")
    stored = rig.client.put("/api/criteria", json=CRITERIA.model_dump(mode="json"))
    read = rig.client.get("/api/criteria")

    assert missing.status_code == 409
    assert missing.json()["error"]["code"] == "criteria_missing"
    assert stored.status_code == 201
    assert stored.json()["data"]["version"] == 1
    assert read.json()["data"]["criteria"]["working_languages"] == ["en", "fr"]


def test_unchanged_criteria_answer_200_with_the_current_version(rig: Rig) -> None:
    rig.client.put("/api/criteria", json=CRITERIA.model_dump(mode="json"))

    again = rig.client.put("/api/criteria", json=CRITERIA.model_dump(mode="json"))

    assert again.status_code == 200
    assert again.json()["data"]["version"] == 1
    assert again.json()["meta"] == {"unchanged": True}


@pytest.mark.parametrize(
    ("content", "field"),
    [
        (b'{"working_languages": ["en"], "seniority": "s", "salary": 1}', "salary"),
        (b'{"seniority": "s"}', "working_languages"),
        (b"not json", "criteria"),
        (b"x" * 200_001, "criteria"),
    ],
    ids=["unknown", "missing", "not-json", "too-large"],
)
def test_bad_criteria_are_422_naming_the_field(rig: Rig, content: bytes, field: str) -> None:
    response = rig.client.put("/api/criteria", content=content)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith(f"{field}: ")
    assert rig.criteria.versions == []


def test_criteria_writes_need_the_cli_header(rig: Rig) -> None:
    bare = TestClient(rig.client.app)

    assert bare.put("/api/criteria", json={}).status_code == 403


def test_a_criteria_store_failure_leaks_nothing(rig: Rig) -> None:
    def broken() -> None:
        raise StoreUnavailable("SELECT secret")

    rig.criteria.current = broken  # type: ignore[method-assign,assignment]

    response = rig.client.get("/api/criteria")

    assert response.status_code == 500
    assert "secret" not in response.text


def test_an_unexpected_criteria_error_is_generic(rig: Rig) -> None:
    def broken() -> None:
        raise RuntimeError("secret")

    rig.criteria.current = broken  # type: ignore[method-assign,assignment]

    response = rig.client.get("/api/criteria")

    assert response.json()["error"]["code"] == "criteria_failed"
    assert "secret" not in response.text


# --------------------------------------------------------------------------- CLI and client


def _args(parse: Any, argv: list[str]) -> argparse.Namespace:  # noqa: ANN401 - a parser adder
    parser = argparse.ArgumentParser()
    parse(parser.add_subparsers(dest="command"))
    return parser.parse_args(argv)


def _printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The command's own stdout lines, without the emitter's JSON lines."""
    return [line for line in capsys.readouterr().out.splitlines() if not line.startswith("{")]


def _client(rig: Rig) -> OfferClient:
    return OfferClient(TestClient(rig.client.app, headers=CLI))


def test_offer_list_and_score_through_the_cli(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    for number in (1, 2):
        rig.add(number)
    rig.scorer.by_no = {1: 30}
    capsys.readouterr()

    assert run_offer(_args(add_offer_parser, ["offer", "score", "1"]), lambda: _client(rig)) == 0
    scored = capsys.readouterr().out.splitlines()
    assert run_offer(_args(add_offer_parser, ["offer", "list"]), lambda: _client(rig)) == 0
    queued = capsys.readouterr().out.splitlines()
    assert run_offer(_args(add_offer_parser, ["offer", "list", "--all"]), lambda: _client(rig)) == 0
    everything = capsys.readouterr().out.splitlines()
    assert run_offer(_args(add_offer_parser, ["offer", "show", "1"]), lambda: _client(rig)) == 0
    shown = capsys.readouterr().out.splitlines()

    assert scored == ["Offer #1 scored 30 (low), target language: en, aging: no"]
    assert queued == [
        "#2 Architect 2 | Corp | -",
        "1 offer",
        "1 hidden (below the threshold or in a language you do not work in): offer list --all",
    ]
    assert everything == [
        "#1 Architect 1 | Corp | - | 30 low | target language: en",
        "#2 Architect 2 | Corp | -",
        "2 offers",
    ]
    assert shown[-2:] == ["target language: en", "score: 30 (low)"]
    assert "aging: no" in shown
    assert all("PROPULSE-RATIONALE" not in line for line in [*scored, *queued, *everything, *shown])


def test_offer_score_refusal_is_named_on_stderr(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add(1)
    rig.scorer.error = CriteriaMissing()
    capsys.readouterr()

    code = run_offer(
        _args(add_offer_parser, ["offer", "score", "1", "--force"]), lambda: _client(rig)
    )

    assert code == 1
    assert capsys.readouterr().err.startswith("criteria_missing: ")


def test_offer_score_with_a_bad_routing_file_names_it(
    rig: Rig,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,  # noqa: ANN401
) -> None:
    broken = tmp_path / "models.toml"
    broken.write_text("not toml [", encoding="utf-8")

    code = run_offer(
        _args(add_offer_parser, ["offer", "score", "1"]), lambda: _client(rig), models_path=broken
    )

    assert code == 1
    assert "models.toml" in capsys.readouterr().err


def test_the_score_timeout_follows_the_scorer_row() -> None:
    assert score_timeout() == 2 * 180 * 3 + 60
    assert score_read_timeout(10**9) == 6 * 60 * 60.0
    with pytest.raises(ImportBudgetError):
        score_read_timeout(float("nan"))


def test_criteria_set_then_show_through_the_cli(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    set_args = _args(add_criteria_parser, ["criteria", "set"])
    show_args = _args(add_criteria_parser, ["criteria", "show"])

    assert run_criteria(set_args, lambda: _client(rig), read=lambda limit: TOML) == 0
    assert _printed(capsys) == ["criteria version 1 stored"]
    assert run_criteria(set_args, lambda: _client(rig), read=lambda limit: TOML) == 0
    assert _printed(capsys) == ["criteria version 1 unchanged"]
    assert run_criteria(show_args, lambda: _client(rig)) == 0
    shown = _printed(capsys)

    assert shown[0].startswith("criteria version 1 (")
    assert "working_languages: en, fr" in shown
    assert "sectors_avoided: -" in shown


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (b"working_languages = [", "not valid UTF-8 TOML"),
        (b"\xff\xfe", "not valid UTF-8 TOML"),
        (b"when = 2026-09-24", "not text, a number or a list"),
        (b"x" * 100_001, "more than"),
    ],
    ids=["bad-toml", "not-utf8", "a-date", "too-large"],
)
def test_criteria_set_refuses_bad_input_before_any_request(
    capsys: pytest.CaptureFixture[str], raw: bytes, fragment: str
) -> None:
    def no_client() -> OfferClient:
        raise AssertionError("no request")

    code = run_criteria(
        _args(add_criteria_parser, ["criteria", "set"]), no_client, read=lambda limit: raw
    )

    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("invalid_input: criteria: ") and fragment in err


def test_criteria_set_unknown_field_exits_2_and_unreadable_stdin_too(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    def closed(limit: int) -> bytes:
        raise ValueError("closed")

    set_args = _args(add_criteria_parser, ["criteria", "set"])
    extra = TOML + b'salary = "high"\n'

    assert run_criteria(set_args, lambda: _client(rig), read=lambda limit: extra) == 2
    assert capsys.readouterr().err.startswith("invalid_input: salary: ")
    assert run_criteria(set_args, lambda: _client(rig), read=closed) == 2
    assert run_criteria(_args(add_criteria_parser, ["criteria", "show"]), lambda: _client(rig)) == 1


def test_the_client_rejects_a_malformed_score_answer() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "data": {"offer": {}}, "error": None})

    client = OfferClient(httpx.Client(transport=httpx.MockTransport(answer), base_url="http://x"))

    with pytest.raises(OfferApiError) as raised:
        client.score(1)

    assert raised.value.code == "bad_response"


def test_render_criteria_and_scored_lines() -> None:
    lines = observability.render_criteria(criteria_version())
    stream = io.StringIO()

    assert lines[0] == "criteria version 1 (2026-09-24T08:00:00.000Z)"
    assert "must_haves: RAG, generative AI" in lines
    assert observability.write_offer_lines(lines, stream=stream)


def test_a_malformed_flag_is_an_envelope_422(rig: Rig) -> None:
    rig.add(1)

    listed = rig.client.get("/api/offers?all=maybe")
    scored = rig.client.post("/api/offers/1/score?force=yes")

    assert listed.status_code == scored.status_code == 422
    assert listed.json()["error"]["message"] == "all: must be true or false"
    assert scored.json()["error"]["message"] == "force: must be true or false"
    assert rig.client.get("/api/offers?all=0").status_code == 200


def test_a_german_offer_leaves_the_default_list_whatever_its_score(rig: Rig) -> None:
    rig.criteria.add(CRITERIA)
    for number in (1, 2):
        rig.add(number)
    rig.scorer.by_no = {1: 60, 2: 60}
    rig.scorer.languages = {1: ("de",)}
    for number in (1, 2):
        rig.client.post(f"/api/offers/{number}/score")

    listing = rig.client.get("/api/offers").json()
    everything = rig.client.get("/api/offers?all=true").json()

    assert [item["display_no"] for item in listing["data"]] == [2]
    assert listing["meta"] == {"hidden": 1, "chrome_hidden": 0}
    assert [item["display_no"] for item in everything["data"]] == [2, 1]
    assert everything["meta"] == {"hidden": 0, "chrome_hidden": 0}


def _scored_with_a_low_dream(rig: Rig) -> None:
    """#1 scores 40 and is a dream, #2 is German, #3 scores 30, #4 scores 90."""
    rig.criteria.add(CRITERIA)
    for number in (1, 2, 3, 4):
        rig.add(number)
    rig.scorer.by_no = {1: 40, 2: 60, 3: 30, 4: 90}
    rig.scorer.languages = {2: ("de",)}
    for number in (1, 2, 3, 4):
        rig.client.post(f"/api/offers/{number}/score")
    assert rig.client.put("/api/offers/1/dream", json={"is_dream": True}).status_code == 200


def test_a_dream_stays_in_the_default_list_and_out_of_the_hidden_count(rig: Rig) -> None:
    _scored_with_a_low_dream(rig)

    listing = rig.client.get("/api/offers").json()
    everything = rig.client.get("/api/offers?all=true").json()
    assert rig.client.put("/api/offers/1/dream", json={"is_dream": False}).status_code == 200
    undreamed = rig.client.get("/api/offers").json()

    assert [(item["display_no"], item["score"]) for item in listing["data"]] == [(4, 90), (1, 40)]
    assert listing["meta"] == {"hidden": 2, "chrome_hidden": 0}
    assert [item["display_no"] for item in everything["data"]] == [4, 2, 1, 3]
    assert everything["meta"] == {"hidden": 0, "chrome_hidden": 0}
    assert [item["display_no"] for item in undreamed["data"]] == [4]
    assert undreamed["meta"] == {"hidden": 3, "chrome_hidden": 0}


def test_offer_list_counts_only_the_offers_left_out(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    _scored_with_a_low_dream(rig)
    capsys.readouterr()

    assert run_offer(_args(add_offer_parser, ["offer", "list"]), lambda: _client(rig)) == 0
    queued = capsys.readouterr().out.splitlines()

    assert [line.split(" ", 1)[0] for line in queued[:2]] == ["#4", "#1"]
    assert queued[2:] == [
        "2 offers",
        "2 hidden (below the threshold or in a language you do not work in): offer list --all",
    ]


def test_offer_score_waits_twice_the_scorer_budget_plus_a_margin() -> None:
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, json={"ok": False, "error": {"code": "x", "message": "m"}})

    def client() -> OfferClient:
        transport = httpx.MockTransport(answer)
        return OfferClient(httpx.Client(transport=transport, base_url="http://x"))

    code = entry.main(argv=["offer", "score", "1"], offer_client=client)

    assert code == 1
    budget = call_budget(load_model_config(), LlmRole.SCORER)
    assert requests[0].extensions["timeout"]["read"] == 2 * budget + 60 == 1140


@pytest.mark.parametrize("query", ["", "?force=true"])
def test_scoring_a_thin_registry_offer_now_hands_it_to_resolution(query: str) -> None:
    offers, scores = MemoryOffers(), MemoryScores()
    inputs = MemoryInputs()
    inputs.versions = [cv_version()]
    gateway = FakeGateway()
    stage = ScoreStage(
        gateway,
        criteria=MemoryCriteria(CRITERIA),
        inputs=inputs,
        scores=scores,
        ledger=MemoryLedger(),
        call_budget_s=60.0,
        chain_version="c" * 16,
    )
    resolver = ResolutionWorker(lambda offer: None, REGISTRY, threshold=50)
    scoring = OfferScoring(
        offers,
        scores,
        MemoryCriteria(CRITERIA),
        stage.run,
        threshold=50,
        clock=lambda: NOW,
        on_scored=resolver.enqueue_if_eligible,
    )
    app = create_app(
        lambda: GREEN, offers=ManualOfferService(offers), scoring=scoring, criteria=scoring, ttl=0
    )
    thales = offers.add(
        RawOffer(
            source=LINKEDIN_SOURCE,
            native_id="4001",
            title="Architecte IA",
            company="Thales",
            location="Paris",
            listing_url="https://www.linkedin.com/jobs/view/4001",
            snippet="Architecte IA · Thales · Paris",
        ),
        hydration="snippet_only",
        description=None,
    ).offer

    with TestClient(app, headers=CLI) as client:
        response = client.post(f"/api/offers/{thales.display_no}/score{query}")

    assert response.status_code == 200
    assert response.json()["data"]["status"] == "skipped"
    assert gateway.calls == []  # the real stage called no model, forced or not
    assert resolver.pending() == 1  # handed over, as the worker's on_scored does
