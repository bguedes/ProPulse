"""Story 4.6: the forced ``POST /api/offers/{ref}/ensemble`` and ``GET …/ensemble/estimate``."""

import asyncio
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.api.ensemble import ENSEMBLE_PATH, build_ensemble_router, declared_too_long
from propulse.api.offer_cli import run_offer
from propulse.api.offer_client import OfferClient
from propulse.domain.ensemble_estimate import EnsembleEstimate
from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.offers import Offer
from propulse.ports.errors import (
    CostCapExceeded,
    EnsembleBusy,
    EstimateUnavailable,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.package_rig import CLI, GREEN
from tests.unit.api.test_ensemble_api import TARGET, _args, _run, _stored

PATH = "/api/offers/3/ensemble"
ESTIMATE = "/api/offers/3/ensemble/estimate"
APP = {"X-ProPulse-Client": "app"}
CROSS_SITE = {**APP, "Sec-Fetch-Site": "cross-site"}
ESTIMATE_OK = EnsembleEstimate(
    projected_micro_eur=40_000, spent_micro_eur=1_800_000, cap_micro_eur=10_000_000
)


class RerunService:
    """Records which path ran; answers a stored run and an estimate, or raises."""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        estimate: EnsembleEstimate | Exception = ESTIMATE_OK,
    ) -> None:
        self.error = error
        self.estimated = estimate
        self.calls: list[tuple[str, UUID | int]] = []

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        self.calls.append(("run", ref))
        return TARGET, _stored(_run())

    def rerun(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        self.calls.append(("rerun", ref))
        if self.error is not None:
            raise self.error
        return TARGET, _stored(_run())

    def latest(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord | None]:
        return TARGET, None

    def estimate(self, ref: UUID | int) -> tuple[Offer, EnsembleEstimate]:
        self.calls.append(("estimate", ref))
        if isinstance(self.estimated, Exception):
            raise self.estimated
        return TARGET, self.estimated


def _client(service: RerunService) -> TestClient:
    return TestClient(create_app(lambda: GREEN, ensemble=service, ttl=0))


def test_a_forced_post_from_the_app_reruns_and_answers_the_new_run() -> None:
    service = RerunService()

    response = _client(service).post(PATH, headers=APP, json={"force": True})

    assert response.status_code == 200
    assert response.json()["data"]["run_id"] == str(_stored(_run()).id)
    assert service.calls == [("rerun", 3)]


@pytest.mark.parametrize("body", [None, {"force": False}, {}])
def test_an_unforced_post_runs_as_before(body: dict[str, bool] | None) -> None:
    service = RerunService()

    response = _client(service).post(PATH, headers=CLI, json=body)

    assert response.status_code == 200
    assert service.calls == [("run", 3)]


@pytest.mark.parametrize(
    "raw",
    [b'{"force": "yes"}', b'{"force": true, "extra": 1}', b"[1]", b"{", b'{"force": 1}'],
)
def test_a_body_that_is_not_exactly_force_is_refused_without_running(raw: bytes) -> None:
    service = RerunService()

    response = _client(service).post(
        PATH, headers={**CLI, "Content-Type": "application/json"}, content=raw
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert service.calls == []


def test_an_oversized_body_is_refused() -> None:
    service = RerunService()
    raw = b'{"force": true' + b" " * 1_000 + b"}"

    response = _client(service).post(
        PATH, headers={**CLI, "Content-Type": "application/json"}, content=raw
    )

    assert response.status_code == 422 and service.calls == []


def test_an_oversized_body_of_whitespace_is_refused_not_read_as_empty() -> None:
    service = RerunService()

    response = _client(service).post(
        PATH, headers={**CLI, "Content-Type": "application/json"}, content=b" " * 1_001
    )

    assert response.status_code == 422 and service.calls == []


def test_a_declared_length_over_the_cap_is_refused_before_the_body_is_read() -> None:
    service = RerunService()
    router = build_ensemble_router(service)  # type: ignore[arg-type]
    endpoint = next(
        route.endpoint  # type: ignore[attr-defined]
        for route in router.routes
        if getattr(route, "path", "") == ENSEMBLE_PATH and "POST" in getattr(route, "methods", ())
    )

    class Unread:
        """A request whose body must never be read."""

        headers = {
            "X-ProPulse-Client": "app",
            "content-length": "5000",
        }

        async def body(self) -> bytes:
            raise AssertionError("the body was read")

    response = asyncio.run(endpoint(Unread(), "3"))

    assert response.status_code == 422 and service.calls == []
    assert declared_too_long(Unread()) is True  # type: ignore[arg-type]


@pytest.mark.parametrize(("declared", "too_long"), [("1000", False), ("1001", True), ("-1", True)])
def test_the_declared_length_is_checked_against_the_cap(declared: str, too_long: bool) -> None:
    class Declared:
        headers = {"content-length": declared}

    assert declared_too_long(Declared()) is too_long  # type: ignore[arg-type]


def test_an_unprojectable_hosted_rerun_answers_estimate_unavailable() -> None:
    service = RerunService(error=EstimateUnavailable("no pricing is loaded"))

    response = _client(service).post(PATH, headers=APP, json={"force": True})

    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "estimate_unavailable",
        "message": "no pricing is loaded",
    }


def test_another_runtime_error_is_not_called_an_unavailable_estimate() -> None:
    response = _client(RerunService(estimate=RuntimeError("boom"))).get(ESTIMATE)

    assert response.status_code == 500
    assert response.json()["error"]["code"] != "estimate_unavailable"
    assert "boom" not in response.text


def test_a_cross_site_or_headerless_rerun_is_refused() -> None:
    service = RerunService()
    client = _client(service)

    assert client.post(PATH, json={"force": True}).status_code == 403
    assert client.post(PATH, headers=CROSS_SITE, json={"force": True}).status_code == 403
    assert client.post(PATH, headers={"X-ProPulse-Client": "page"}).status_code == 403
    assert service.calls == []


def test_a_cap_breach_answers_cost_cap_exceeded_and_runs_nothing() -> None:
    breach = CostCapExceeded(month_to_date=9_500_000, projection=600_000, cap=10_000_000)

    response = _client(RerunService(error=breach)).post(PATH, headers=APP, json={"force": True})

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "cost_cap_exceeded"
    assert "monthly_cap_eur" in error["message"]


def test_a_busy_offer_answers_ensemble_busy() -> None:
    response = _client(RerunService(error=EnsembleBusy(3))).post(
        PATH, headers=APP, json={"force": True}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ensemble_busy"


def test_a_store_failure_leaks_no_message() -> None:
    response = _client(RerunService(error=StoreError("secret path"))).post(
        PATH, headers=APP, json={"force": True}
    )

    assert response.status_code == 500
    assert "secret path" not in response.text


def test_the_estimate_answers_the_projection_what_is_left_and_the_cap() -> None:
    service = RerunService()

    response = _client(service).get(ESTIMATE)

    assert response.status_code == 200
    assert response.json()["data"] == {
        "display_no": 3,
        "projected_micro_eur": 40_000,
        "spent_micro_eur": 1_800_000,
        "cap_micro_eur": 10_000_000,
        "remaining_micro_eur": 8_200_000,
        "breaches_cap": False,
        "local": False,
    }
    assert service.calls == [("estimate", 3)]


def test_an_estimate_over_the_cap_says_so() -> None:
    over = EnsembleEstimate(
        projected_micro_eur=600_000, spent_micro_eur=9_500_000, cap_micro_eur=10_000_000
    )

    data = _client(RerunService(estimate=over)).get(ESTIMATE).json()["data"]

    assert data["breaches_cap"] is True and data["remaining_micro_eur"] == 500_000


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (EstimateUnavailable("no projection"), 500, "estimate_unavailable"),
        (StoreError("ledger"), 500, "store_unavailable"),
        (OfferNotHydrated("no text"), 409, "offer_not_hydrated"),
        (OfferNotScored("no score"), 409, "offer_not_scored"),
    ],
)
def test_an_estimate_that_cannot_be_made_names_why(
    error: Exception, status: int, code: str
) -> None:
    response = _client(RerunService(estimate=error)).get(ESTIMATE)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "no projection" not in response.text


def test_the_estimate_needs_a_valid_ref() -> None:
    response = _client(RerunService()).get("/api/offers/x!/ensemble/estimate")

    assert response.status_code == 422


def test_the_schema_documents_the_estimate_route_and_the_optional_body() -> None:
    schema = create_app(lambda: GREEN, ensemble=RerunService(), ttl=0).openapi()

    estimate = schema["paths"]["/api/offers/{ref}/ensemble/estimate"]["get"]["responses"]
    assert estimate["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/EnsembleEstimateViewEnvelope"
    }
    assert set(estimate) - {"200"} == {"404", "409", "422", "500"}
    body = schema["paths"]["/api/offers/{ref}/ensemble"]["post"]["requestBody"]
    assert body["required"] is False
    assert body["content"]["application/json"]["schema"]["properties"]["force"]["type"] == (
        "boolean"
    )


def test_offer_ensemble_force_reruns_through_the_forced_body(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = RerunService()

    code = run_offer(
        _args(["offer", "ensemble", "3", "--force"]), lambda: OfferClient(_client(service))
    )

    assert code == 0
    assert service.calls == [("rerun", 3)]
    assert "Winner" in capsys.readouterr().out


def test_offer_ensemble_without_force_runs_as_before() -> None:
    service = RerunService()

    assert run_offer(_args(["offer", "ensemble", "3"]), lambda: OfferClient(_client(service))) == 0

    assert service.calls == [("run", 3)]


def test_offer_ensemble_force_names_a_cap_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    breach = CostCapExceeded(month_to_date=9_500_000, projection=600_000, cap=10_000_000)
    client = OfferClient(_client(RerunService(error=breach)))

    code = run_offer(_args(["offer", "ensemble", "3", "--force"]), lambda: client)

    assert code != 0
    assert capsys.readouterr().err.startswith("cost_cap_exceeded: ")
