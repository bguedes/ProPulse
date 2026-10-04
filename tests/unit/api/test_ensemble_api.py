"""Stories 4.1 and 4.2: ``POST /api/offers/{ref}/ensemble`` and ``offer ensemble N``."""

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
    NO_SURVIVOR,
    ensemble_timeout,
    no_candidate_remedy,
    no_survivor_remedy,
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
    DiscardedCandidate,
    DiscardGate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    GateFailure,
)
from propulse.domain.llm import LlmRole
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


def _survivor(adapter: EnsembleAdapter) -> GatedCandidate:
    return GatedCandidate(
        adapter=adapter,
        role=adapter.role,
        cv=adapted_document(),
        duration_ms=1500,
        gate_duration_ms=500,
        missing_keywords=("RAG",) if adapter is EnsembleAdapter.BALANCED else (),
    )


FABRICATED = GateFailure(gate=DiscardGate.CLAIMS, codes=("fabricated:no_source:0123456789abcdef",))
TONE = GateFailure(gate=DiscardGate.TONE, codes=("em_dash", "banned_phrase:synergy"))


def _run(
    *dropped: EnsembleAdapter,
    discarded: dict[EnsembleAdapter, tuple[GateFailure, ...]] | None = None,
) -> EnsembleRun:
    gone = discarded or {}
    written = [a for a in EnsembleAdapter if a not in dropped]
    return EnsembleRun(
        candidates=tuple(_candidate(a) for a in written),
        dropped=tuple(
            DroppedNode(adapter=a, reason="timeout", duration_ms=900_000) for a in dropped
        ),
        survivors=tuple(_survivor(a) for a in written if a not in gone),
        discarded=tuple(
            DiscardedCandidate(adapter=a, failures=failures, duration_ms=2000, gate_duration_ms=500)
            for a, failures in gone.items()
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
    assert data["status"] == "ok" and data["reason"] is None
    assert [c["adapter"] for c in data["survivors"]] == ["ats", "balanced"]
    assert data["survivors"][0]["role"] == "ENSEMBLE_ATS"
    assert data["survivors"][0]["status"] == "kept"
    assert data["survivors"][0]["sections"][0] == "header"
    assert data["survivors"][1]["missing_keywords"] == ["RAG"]
    assert data["discarded"] == []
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
        "Offer #3: Ensemble ran 3 adapters at once: 2 kept, 0 discarded, 1 dropped (nothing stored)"
    )
    assert out[1].split() == ["ats", "dropped", "900.0", "s", "reason:", "timeout"]
    assert out[2].split()[:7] == ["recruiter", "kept", "1.5", "s,", "gate", "0.5", "s"]
    assert "sections: header, summary (1), experience" in out[2]
    assert "missing keywords" not in out[2]
    assert out[3].split()[0] == "balanced"
    assert out[3].endswith("; missing keywords: RAG")
    assert out[4] == "Status: ok"
    assert ADAPTED_MARKER not in "\n".join(out)


def test_offer_ensemble_shows_the_gates_that_discarded_a_candidate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _run(discarded={EnsembleAdapter.RECRUITER: (FABRICATED, TONE)})
    service = FakeService(run)

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(service))

    assert code == 0
    out = capsys.readouterr().out.splitlines()
    assert "2 kept, 1 discarded, 0 dropped" in out[0]
    assert out[2] == (
        "  recruiter  discarded  2.0 s, gate 0.5 s  by claims "
        "(fabricated:no_source:0123456789abcdef); tone (em_dash, banned_phrase:synergy)"
    )
    assert out[-1] == "Status: ok"


def test_a_gate_error_is_spelled_as_the_status_reason_spells_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    errored = GateFailure(gate=DiscardGate.ERROR, codes=("LlmUnavailable",))
    run = _run(EnsembleAdapter.ATS, discarded={EnsembleAdapter.RECRUITER: (errored,)})

    run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(FakeService(run)))

    out = capsys.readouterr().out.splitlines()
    assert out[2].endswith("by error: LlmUnavailable")
    assert out[-1].endswith("recruiter discarded by error: LlmUnavailable")


def test_a_degraded_run_exits_0_and_names_its_reason(capsys: pytest.CaptureFixture[str]) -> None:
    run = _run(EnsembleAdapter.ATS, discarded={EnsembleAdapter.RECRUITER: (TONE,)})

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(FakeService(run)))

    assert code == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "Status: degraded: ats dropped: timeout; recruiter discarded by tone"


GATE_TIMEOUT = GateFailure(gate=DiscardGate.TIMEOUT)
CAPPED = GateFailure(gate=DiscardGate.ERROR, codes=("CostCapExceeded",))


def test_a_run_without_a_survivor_exits_1_with_a_remedy_naming_the_gates(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _run(
        EnsembleAdapter.ATS,
        discarded={EnsembleAdapter.RECRUITER: (FABRICATED,), EnsembleAdapter.BALANCED: (TONE,)},
    )

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(FakeService(run)))

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines()[-1].startswith("Status: no_survivor: ats dropped: timeout")
    assert captured.err == (
        f"{NO_SURVIVOR}: no candidate passed the gates (claims, tone): ats dropped: timeout; "
        "recruiter discarded by claims; balanced discarded by tone. A discarded candidate is "
        "never repaired: run `uv run python -m companion offer ensemble 3` again for new "
        "candidates, or `uv run python -m companion offer adapt 3`, which retries with each "
        "gate's findings\n"
    )


def test_a_gate_timeout_remedy_names_the_extractor_rows_timeout() -> None:
    run = _run(
        EnsembleAdapter.ATS,
        discarded={
            EnsembleAdapter.RECRUITER: (FABRICATED,),
            EnsembleAdapter.BALANCED: (GATE_TIMEOUT,),
        },
    )

    remedy = no_survivor_remedy(run_view(offer(3), run))

    assert remedy == (
        f"{NO_SURVIVOR}: no candidate passed the gates, at least one gate on its timeout "
        "(ats dropped: timeout; recruiter discarded by claims; balanced discarded by timeout): "
        "raise timeout_s of the CLAIM_EXTRACTOR row in config/models.toml, or use a faster "
        "model, then run `uv run python -m companion offer ensemble 3` again"
    )


def test_a_capped_run_remedy_names_the_cap_not_running_again() -> None:
    run = EnsembleRun(
        candidates=tuple(_candidate(a) for a in EnsembleAdapter),
        discarded=tuple(DiscardedCandidate(adapter=a, failures=(CAPPED,)) for a in EnsembleAdapter),
    )

    remedy = no_survivor_remedy(run_view(offer(3), run))

    assert remedy == (
        "cost_cap_exceeded: no candidate was gated: the cost cap refused the calls (ats "
        "discarded by error: CostCapExceeded; recruiter discarded by error: CostCapExceeded; "
        "balanced discarded by error: CostCapExceeded); running it again is refused again "
        "until monthly_cap_eur in config/pricing.toml is raised or the month turns"
    )


def test_a_cap_refusal_beside_another_failure_is_not_the_cap_remedy() -> None:
    run = _run(
        discarded={
            EnsembleAdapter.ATS: (CAPPED,),
            EnsembleAdapter.RECRUITER: (CAPPED,),
            EnsembleAdapter.BALANCED: (TONE,),
        }
    )

    assert no_survivor_remedy(run_view(offer(3), run)).startswith(f"{NO_SURVIVOR}: ")


def test_a_remedy_without_a_reason_never_prints_none() -> None:
    view = run_view(offer(3), _run(discarded={a: (TONE,) for a in EnsembleAdapter}))
    bare = view.model_copy(update={"reason": None})

    remedy = no_survivor_remedy(bare)

    assert "None" not in remedy
    assert "(tone): no candidate survived." in remedy


def test_the_route_answers_a_discarded_candidate_and_a_degraded_reason() -> None:
    run = _run(EnsembleAdapter.ATS, discarded={EnsembleAdapter.RECRUITER: (FABRICATED, TONE)})

    response = _app(FakeService(run)).post(PATH, headers=CLI)

    data = response.json()["data"]
    assert data["status"] == "degraded"
    assert data["reason"] == "ats dropped: timeout; recruiter discarded by claims and tone"
    assert data["discarded"] == [
        {
            "adapter": "recruiter",
            "role": "ENSEMBLE_RECRUITER",
            "status": "discarded",
            "duration_ms": 2000,
            "gate_duration_ms": 500,
            "failures": [
                {"gate": "claims", "codes": ["fabricated:no_source:0123456789abcdef"]},
                {"gate": "tone", "codes": ["em_dash", "banned_phrase:synergy"]},
            ],
        }
    ]
    assert [item["adapter"] for item in data["survivors"]] == ["balanced"]


def test_the_route_answers_no_survivor_with_its_reason() -> None:
    run = _run(
        EnsembleAdapter.ATS,
        discarded={
            EnsembleAdapter.RECRUITER: (GATE_TIMEOUT,),
            EnsembleAdapter.BALANCED: (TONE,),
        },
    )

    response = _app(FakeService(run)).post(PATH, headers=CLI)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "no_survivor" and data["survivors"] == []
    assert data["reason"] == (
        "ats dropped: timeout; recruiter discarded by timeout; balanced discarded by tone"
    )
    assert data["discarded"][0]["failures"] == [{"gate": "timeout", "codes": []}]
    assert ADAPTED_MARKER not in response.text


def test_offer_ensemble_exits_1_with_a_remedy_when_every_adapter_dropped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = FakeService(_run(*EnsembleAdapter))

    code = run_offer(_args(["offer", "ensemble", "3"]), lambda: _cli(service))

    assert code == 1
    captured = capsys.readouterr()
    assert "0 kept, 0 discarded, 3 dropped" in captured.out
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


def test_the_read_timeout_is_the_slowest_chain_plus_a_margin() -> None:
    routing = load_model_config()
    slowest = max(call_budget(routing, a.role) for a in EnsembleAdapter)
    gate = call_budget(routing, LlmRole.CLAIM_EXTRACTOR) + NODE_TIMEOUT_MARGIN_S

    assert ensemble_timeout() == slowest + NODE_TIMEOUT_MARGIN_S + gate + ENSEMBLE_MARGIN_SECONDS
    assert ensemble_read_timeout([1.0, 5.0, 3.0]) == 5.0 + ENSEMBLE_MARGIN_SECONDS
    assert ensemble_read_timeout([10**9]) == MAX_ADAPT_READ_TIMEOUT_SECONDS
    for bad in ([], [float("inf")], [-100.0]):
        with pytest.raises(ImportBudgetError):
            ensemble_read_timeout(bad)


def test_render_orders_adapters_and_never_shows_text() -> None:
    view = run_view(offer(3), _run(EnsembleAdapter.BALANCED))

    lines = render_ensemble(view)

    assert [line.split()[0] for line in lines[1:-1]] == ["ats", "recruiter", "balanced"]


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

    assert lines[0].startswith("Offer #3: Ensemble ran 1 adapters at once: 0 kept, 0 discarded")


def test_the_no_survivor_remedy_falls_back_to_the_drop_reasons() -> None:
    view = _view("timeout", "timeout", "timeout")

    assert no_survivor_remedy(view) == no_candidate_remedy(view)
