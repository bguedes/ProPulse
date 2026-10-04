"""Story 4.1: ``POST /api/offers/{ref}/ensemble`` and ``offer ensemble N``."""

import argparse
import threading
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.api.ensemble import EnsembleRunView, run_view
from propulse.api.ensemble_cli import (
    ENSEMBLE_FAILED,
    ensemble_timeout,
    no_candidate_remedy,
    render_ensemble,
)
from propulse.api.offer_cli import add_offer_parser, run_offer
from propulse.api.offer_client import (
    ENSEMBLE_MARGIN_SECONDS,
    MAX_ADAPT_READ_TIMEOUT_SECONDS,
    OfferClient,
    ensemble_read_timeout,
)
from propulse.config.models import ImportBudgetError, call_budget, load_model_config
from propulse.domain.ensemble import (
    NODE_TIMEOUT_MARGIN_S,
    CvCandidate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
)
from propulse.domain.offers import Offer
from propulse.ensemble.service import EnsembleService
from propulse.ports.errors import (
    EnsembleBusy,
    NoCvImported,
    OfferNotFound,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.package_rig import CLI, GREEN
from tests.fixtures.scoring import offer
from tests.unit.api.support import report_green

PATH = "/api/offers/3/ensemble"


def _candidate(adapter: EnsembleAdapter) -> CvCandidate:
    return CvCandidate(adapter=adapter, role=adapter.role, cv=adapted_document(), duration_ms=1500)


def _run(*dropped: EnsembleAdapter) -> EnsembleRun:
    return EnsembleRun(
        candidates=tuple(_candidate(a) for a in EnsembleAdapter if a not in dropped),
        dropped=tuple(
            DroppedNode(adapter=a, reason="timeout", duration_ms=900_000) for a in dropped
        ),
    )


class FakeService:
    """Answers one run, or raises; records the refs it was asked for."""

    def __init__(self, run: EnsembleRun | None = None, error: Exception | None = None) -> None:
        self.result = run or _run()
        self.error = error
        self.refs: list[UUID | int] = []
        self.offer = offer(3)

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRun]:
        self.refs.append(ref)
        if self.error is not None:
            raise self.error
        return self.offer, self.result


def _app(service: FakeService, green: bool = True) -> TestClient:
    report = GREEN if green else report_green(False)
    return TestClient(create_app(lambda: report, ensemble=service, ttl=0))


def test_the_route_answers_each_adapter_without_cv_text() -> None:
    service = FakeService(_run(EnsembleAdapter.RECRUITER))

    response = _app(service).post(PATH, headers=CLI)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["display_no"] == 3
    assert [c["adapter"] for c in data["candidates"]] == ["ats", "balanced"]
    assert data["candidates"][0]["role"] == "ENSEMBLE_ATS"
    assert data["candidates"][0]["status"] == "ok"
    assert data["candidates"][0]["sections"][0] == "header"
    assert data["dropped"] == [
        {
            "adapter": "recruiter",
            "role": "ENSEMBLE_RECRUITER",
            "status": "dropped",
            "duration_ms": 900_000,
            "reason": "timeout",
        }
    ]
    assert ADAPTED_MARKER not in response.text
    assert service.refs == [3]


def test_the_route_requires_the_cli_header_and_a_valid_ref() -> None:
    service = FakeService()
    client = _app(service)

    assert client.post(PATH).status_code == 403
    bad = client.post("/api/offers/x!/ensemble", headers=CLI)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_input"
    assert service.refs == []


def test_the_route_waits_for_a_green_gate() -> None:
    service = FakeService()

    response = _app(service, green=False).post(PATH, headers=CLI)

    assert response.status_code == 503
    assert service.refs == []


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (OfferNotHydrated(3), 409, "offer_not_hydrated"),
        (OfferNotScored(3), 409, "offer_not_scored"),
        (NoCvImported("none"), 409, "no_cv_imported"),
        (StoreError("PROPULSE-SECRET"), 500, "store_unavailable"),
        (OfferNotFound("no Offer #3"), 404, "offer_not_found"),
        (EnsembleBusy(3), 409, "ensemble_busy"),
    ],
)
def test_the_route_refuses_exactly_as_adapt_does(error: Exception, status: int, code: str) -> None:
    response = _app(FakeService(error=error)).post(PATH, headers=CLI)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "PROPULSE-SECRET" not in response.text


def _args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_offer_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(argv)


def _cli(service: FakeService) -> OfferClient:
    return OfferClient(_app(service))


def test_offer_ensemble_prints_one_line_per_adapter(capsys: pytest.CaptureFixture[str]) -> None:
    service = FakeService(_run(EnsembleAdapter.ATS))

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(service))

    assert code == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == (
        "Offer #3: Ensemble ran 3 adapters at once, 2 candidates, 1 dropped (nothing stored)"
    )
    assert out[1].split() == ["ats", "dropped", "900.0", "s", "reason:", "timeout"]
    assert out[2].split()[:4] == ["recruiter", "ok", "1.5", "s"]
    assert "sections: header, summary (1), experience" in out[2]
    assert out[3].split()[0] == "balanced"
    assert ADAPTED_MARKER not in "\n".join(out)


def test_offer_ensemble_exits_1_with_a_remedy_when_every_adapter_dropped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = FakeService(_run(*EnsembleAdapter))

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(service))

    assert code == 1
    captured = capsys.readouterr()
    assert "0 candidates, 3 dropped" in captured.out
    assert captured.err.startswith(f"{ENSEMBLE_FAILED}: every adapter was dropped")
    assert "offer ensemble 3" in captured.err


def test_offer_ensemble_names_a_refusal_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    service = FakeService(error=OfferNotHydrated(3))

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(service))

    assert code == 1
    assert capsys.readouterr().err.startswith("offer_not_hydrated: ")


def test_offer_ensemble_refuses_a_broken_routing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "models.toml"
    broken.write_text("not toml [", encoding="utf-8")

    code = run_offer(
        _args(["offer", "ensemble", "3"]), lambda: _cli(FakeService()), models_path=broken
    )

    assert code == 1
    assert capsys.readouterr().err.startswith("models.toml")


def test_the_read_timeout_is_the_slowest_node_plus_a_margin() -> None:
    routing = load_model_config()
    slowest = max(call_budget(routing, a.role) for a in EnsembleAdapter)

    assert ensemble_timeout() == slowest + NODE_TIMEOUT_MARGIN_S + ENSEMBLE_MARGIN_SECONDS
    assert ensemble_read_timeout([1.0, 5.0, 3.0]) == 5.0 + ENSEMBLE_MARGIN_SECONDS
    assert ensemble_read_timeout([10**9]) == MAX_ADAPT_READ_TIMEOUT_SECONDS
    for bad in ([], [float("inf")], [-100.0]):
        with pytest.raises(ImportBudgetError):
            ensemble_read_timeout(bad)


def test_render_orders_adapters_and_never_shows_text() -> None:
    view = run_view(offer(3), _run(EnsembleAdapter.BALANCED))

    lines = render_ensemble(view)

    assert [line.split()[0] for line in lines[1:]] == ["ats", "recruiter", "balanced"]


def test_the_route_takes_a_uuid_ref() -> None:
    service = FakeService()
    ref = UUID("01a1014b-0000-7000-8000-000000000003")

    response = _app(service).post(f"/api/offers/{ref}/ensemble", headers=CLI)

    assert response.status_code == 200
    assert service.refs == [ref]


def test_a_busy_refusal_names_the_remedy() -> None:
    response = _app(FakeService(error=EnsembleBusy(3))).post(PATH, headers=CLI)

    assert "offer ensemble 3" in response.json()["error"]["message"]


def test_the_service_refuses_a_second_run_of_the_same_offer() -> None:
    target = offer(3)
    entered, release = threading.Event(), threading.Event()

    def slow(found: Offer) -> EnsembleRun:
        entered.set()
        release.wait(5.0)
        return _run()

    service = EnsembleService(lambda ref: target, slow)
    first = threading.Thread(target=service.run, args=(3,))
    first.start()
    try:
        assert entered.wait(5.0)
        with pytest.raises(EnsembleBusy):
            service.run(target.id)
    finally:
        release.set()
        first.join(5.0)
    assert service.run(3)[1] == _run()  # free again once the first ended


class RecordingClient(OfferClient):
    """Records each request's method, path and read timeout (``None``: the client's own)."""

    requests: ClassVar[list[tuple[str, str, float | None]]] = []

    def _envelope(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        read_timeout_s: float | None = None,
    ) -> tuple[object, object]:
        RecordingClient.requests.append((method, path, read_timeout_s))
        return super()._envelope(method, path, body=body, read_timeout_s=read_timeout_s)


def test_offer_ensemble_forwards_its_long_read_timeout() -> None:
    RecordingClient.requests = []

    def client() -> OfferClient:
        return RecordingClient(_app(FakeService()))

    assert run_offer(_args(["offer", "ensemble", "3"]), client) == 0

    assert RecordingClient.requests == [("POST", "/api/offers/3/ensemble", ensemble_timeout())]


def _view(*reasons: str) -> EnsembleRunView:
    adapters = list(EnsembleAdapter)[: len(reasons)]
    run = EnsembleRun(
        dropped=tuple(
            DroppedNode(adapter=a, reason=r) for a, r in zip(adapters, reasons, strict=True)
        )
    )
    return run_view(offer(3), run)


@pytest.mark.parametrize(
    ("reasons", "start", "names"),
    [
        (("CostCapExceeded",) * 3, "cost_cap_exceeded: ", "cost cap"),
        (("timeout", "LlmUnavailable", "timeout"), f"{ENSEMBLE_FAILED}: ", "timeout_s"),
        (("LlmUnavailable",) * 3, f"{ENSEMBLE_FAILED}: ", "model server"),
        (("CostCapExceeded", "LlmUnavailable"), f"{ENSEMBLE_FAILED}: ", "model server"),
        ((), f"{ENSEMBLE_FAILED}: ", "no adapter reported"),
    ],
)
def test_the_no_candidate_remedy_follows_the_drop_reasons(
    reasons: tuple[str, ...], start: str, names: str
) -> None:
    remedy = no_candidate_remedy(_view(*reasons))

    assert remedy.startswith(start)
    assert names in remedy
    assert "offer ensemble 3" in remedy


def test_the_heading_counts_what_the_server_returned() -> None:
    lines = render_ensemble(_view("timeout"))

    assert lines[0].startswith("Offer #3: Ensemble ran 1 adapters at once, 0 candidates, 1 dropped")
