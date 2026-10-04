"""Story 4.6: one run's cost projected before it runs, and the re-run behind a pre-run cap check.

The Ensemble lists the seven calls a run would make without calling a model; the projection
prices each at the dearest hosted row of its role's fallback chain, every attempt counted, sized
with the gateway's own estimator (0 for a wholly local chain); the service refuses a re-run whose
hosted projection breaches the cap, nothing run, audits each request, and hands a new run to the
adoption path when generation's Ensemble is on.
"""

import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import MappingProxyType
from uuid import UUID

import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm.openai_compatible_provider import (
    OpenAICompatibleProvider,
    byte_estimate,
)
from propulse.adapters.llm.projection import CostProjection
from propulse.config.models import ModelConfig, ModelRow
from propulse.config.pricing import Pricing, PricingError, load_pricing
from propulse.config.providers import Endpoint
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cost import ModelRates, month_of, project_cost
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import EnsembleAdapter, EnsembleRun, JudgeDecision
from propulse.domain.ensemble_estimate import EnsembleEstimate, PlannedCall
from propulse.domain.ensemble_record import EnsembleRecord, record_of
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.offers import Offer
from propulse.ensemble import Ensemble
from propulse.ensemble.prompt_files import load_judge_prompt, load_prompts
from propulse.ensemble.prompting import (
    adapter_messages,
    build_judge_template,
    build_template,
    judge_messages,
)
from propulse.ensemble.service import FALLBACK_EVENT, RERUN_REQUESTED_EVENT, EnsembleService
from propulse.pipeline.stages.adapt_gate import gate_messages
from propulse.ports.errors import (
    CostCapExceeded,
    EnsembleBusy,
    EstimateUnavailable,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.ensemble import (
    CHAINS,
    EXTRACT_PROMPT,
    ScriptedJudge,
    ScriptedSource,
    budgets,
    inputs_for,
)
from tests.fixtures.scoring import offer
from tests.unit.adapters.llm.support import InMemoryLedger, local_row, routing

TARGET = offer(4)
RUN_ID = UUID("01a1014b-0000-7000-8000-0000000000bb")
JUNE = "2026-06"
SEVEN_ROLES = (
    LlmRole.ENSEMBLE_ATS,
    LlmRole.ENSEMBLE_RECRUITER,
    LlmRole.ENSEMBLE_BALANCED,
    LlmRole.CLAIM_EXTRACTOR,
    LlmRole.CLAIM_EXTRACTOR,
    LlmRole.CLAIM_EXTRACTOR,
    LlmRole.JUDGE,
)
MESSAGES = (
    ChatMessage(role="system", content="Judge the candidates."),
    ChatMessage(role="user", content="é" * 3000),
)
RATES = ModelRates(
    input_per_mtok=Decimal(2),
    output_per_mtok=Decimal(8),
    cache_read_per_mtok=Decimal(2),
    cache_write_per_mtok=Decimal(2),
)
DEAR = ModelRates(
    input_per_mtok=Decimal(20),
    output_per_mtok=Decimal(80),
    cache_read_per_mtok=Decimal(20),
    cache_write_per_mtok=Decimal(20),
)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Untouchable:
    """A gateway that fails the test on any call: the estimate must never reach a model."""

    def __init__(self) -> None:
        self.calls = 0

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        self.calls += 1
        raise AssertionError(f"the estimate called {role.value}")


class CountingSource(ScriptedSource):
    """The scripted source, failing the test on any model call."""

    def generate_candidate(self, *args: object, **kwargs: object) -> CvDocument:
        raise AssertionError("the estimate generated a candidate")


def _ensemble(gateway: object, source: ScriptedSource | None = None) -> Ensemble:
    return Ensemble(
        source or CountingSource(),
        gateway=gateway,  # type: ignore[arg-type]
        budgets=budgets(),
        chain_versions=CHAINS,
    )


def _stored(run: EnsembleRun | None = None) -> EnsembleRecord:
    new = record_of(
        run or EnsembleRun(), offer_id=TARGET.id, run_key="a" * 16, config_version="b" * 16
    )
    return EnsembleRecord.model_validate(
        {**new.model_dump(), "id": RUN_ID, "created_at": "2026-10-03T07:00:00.000Z"}
    )


def _call(role: LlmRole) -> PlannedCall:
    return PlannedCall(role, MESSAGES, JudgeDecision)


# ------------------------------------------------------------------ the domain


def _estimate(projected: int, spent: int, cap: int = 10_000_000) -> EnsembleEstimate:
    return EnsembleEstimate(projected_micro_eur=projected, spent_micro_eur=spent, cap_micro_eur=cap)


def test_an_estimate_states_what_is_left_and_whether_it_breaches_the_cap() -> None:
    within = _estimate(40_000, 1_800_000)

    assert within.remaining_micro_eur == 8_200_000 and not within.breaches_cap
    assert _estimate(40_001, 9_960_000).breaches_cap
    assert not _estimate(40_000, 9_960_000).breaches_cap
    assert _estimate(1, 12_000_000).breaches_cap


def test_a_local_run_never_breaches_the_cap_even_over_it() -> None:
    over = _estimate(0, 12_000_000)

    assert over.remaining_micro_eur == 0
    assert not over.breaches_cap  # a local call is never blocked


# ------------------------------------------------------------------ the projection


def _hosted(
    name: str, *, model: str = "claude-opus-5", retries: int = 1, **extra: object
) -> ModelRow:
    return ModelRow.model_validate(
        {
            "name": name,
            "provider": Provider.ANTHROPIC,
            "model": model,
            "effort": "medium",
            "timeout_s": 180,
            "max_retries": retries,
            "max_output_tokens": 16000,
            **extra,
        }
    )


def _june() -> datetime:
    moment = datetime(2026, 6, 15, 9, tzinfo=UTC)
    assert month_of(moment) == JUNE
    return moment


def _anthropic_tokens(row: ModelRow, call: PlannedCall) -> int:
    """The gateway's byte estimator over the body the projection sizes for an Anthropic row."""
    from propulse.adapters.llm.openai_chat import response_format

    return byte_estimate(
        {
            "model": row.model,
            "messages": [message.model_dump() for message in call.messages],
            "max_tokens": row.max_output_tokens,
            "response_format": response_format(call.schema),
        }
    )


def test_local_chains_project_zero_say_so_and_the_month_is_read_from_the_ledger() -> None:
    ledger = InMemoryLedger({JUNE: 1_234})
    projection = CostProjection(routing(), load_pricing(), ledger, now=_june)
    calls = [_call(role) for role in SEVEN_ROLES]

    assert projection.projected_cost(calls) == 0
    assert projection.all_local(calls)
    assert projection.month_to_date() == 1_234
    assert ledger.reads == [JUNE]
    assert projection.cap_micro_eur == load_pricing().cap_micro_eur


def test_a_hosted_judge_costs_every_attempt_its_row_allows() -> None:
    pricing = load_pricing()
    row = _hosted(LlmRole.JUDGE.value, retries=2)
    projection = CostProjection(routing(row), pricing, InMemoryLedger())
    call = _call(LlmRole.JUDGE)

    tokens = _anthropic_tokens(row, call)
    once = project_cost(pricing.rates(row.price_key), pricing.eur_per_usd, tokens, 16000)
    assert projection.projected_cost([call]) == once * 3 > 0
    assert not projection.all_local([call])


def test_a_local_row_with_a_hosted_fallback_is_priced_at_the_fallback() -> None:
    pricing = load_pricing()
    fallback = _hosted("JUDGE_CLOUD")
    judge = local_row(LlmRole.JUDGE.value, fallback="JUDGE_CLOUD")
    config = ModelConfig(rows={**routing().rows, "JUDGE": judge, "JUDGE_CLOUD": fallback})
    projection = CostProjection(config, pricing, InMemoryLedger())
    call = _call(LlmRole.JUDGE)

    once = project_cost(
        pricing.rates(fallback.price_key),
        pricing.eur_per_usd,
        _anthropic_tokens(fallback, call),
        16000,
    )
    assert projection.projected_cost([call]) == once * 2 > 0  # never "free"
    assert not projection.all_local([call])


def test_the_dearest_hosted_row_of_a_chain_sets_the_call_cost() -> None:
    cheap = _hosted(LlmRole.JUDGE.value, model="cheap", fallback="JUDGE_CLOUD", retries=0)
    dear = _hosted("JUDGE_CLOUD", model="dear", retries=0)
    config = ModelConfig(rows={**routing().rows, "JUDGE": cheap, "JUDGE_CLOUD": dear})
    pricing = Pricing(
        eur_per_usd=Decimal(1),
        cap_micro_eur=10_000_000,
        models=MappingProxyType({"cheap": RATES, "dear": DEAR}),
    )
    call = _call(LlmRole.JUDGE)

    cost = CostProjection(config, pricing, InMemoryLedger()).projected_cost([call])

    assert cost == project_cost(DEAR, Decimal(1), _anthropic_tokens(dear, call), 16000)


def test_an_openai_compatible_row_is_sized_by_the_gateways_own_estimate_of_its_body() -> None:
    endpoint = Endpoint.model_validate(
        {
            "name": "acme",
            "base_url": "https://api.acme.example/v1",
            "structured_mode": "strict_schema",
            "reasoning_style": "reasoning_effort",
            "data_policy": "test only",
        }
    )
    row = ModelRow.model_validate(
        {
            "name": LlmRole.JUDGE.value,
            "provider": Provider.OPENAI_COMPATIBLE,
            "endpoint": "acme",
            "model": "gpt-x",
            "timeout_s": 60,
            "max_retries": 1,
            "max_output_tokens": 500,
        }
    )
    table = {**routing().rows, "JUDGE": row}
    config = ModelConfig(
        rows=MappingProxyType(table), endpoints=MappingProxyType({"acme": endpoint})
    )
    pricing = Pricing(
        eur_per_usd=Decimal(1),
        cap_micro_eur=10_000_000,
        models=MappingProxyType({"acme:gpt-x": RATES}),
    )
    call = _call(LlmRole.JUDGE)

    cost = CostProjection(config, pricing, InMemoryLedger()).projected_cost([call])

    counted = OpenAICompatibleProvider(endpoint, "key").count_tokens(
        row, MESSAGES, JudgeDecision, 1.0
    )
    assert cost == project_cost(RATES, Decimal(1), counted, 500) * 2


def test_a_hosted_row_without_rates_is_refused() -> None:
    empty = Pricing(
        eur_per_usd=load_pricing().eur_per_usd, cap_micro_eur=1, models=MappingProxyType({})
    )
    projection = CostProjection(routing(_hosted(LlmRole.JUDGE.value)), empty, InMemoryLedger())

    with pytest.raises(PricingError):
        projection.projected_cost([_call(LlmRole.JUDGE)])


def test_without_pricing_a_hosted_plan_is_unestimable_and_a_local_one_still_local() -> None:
    hosted = CostProjection(routing(_hosted(LlmRole.JUDGE.value)), None, InMemoryLedger())
    local = CostProjection(routing(), None, InMemoryLedger())

    with pytest.raises(EstimateUnavailable):
        hosted.projected_cost([_call(LlmRole.JUDGE)])
    assert local.projected_cost([_call(LlmRole.JUDGE)]) == 0
    assert local.all_local([_call(LlmRole.JUDGE)])
    with pytest.raises(EstimateUnavailable):
        _ = local.cap_micro_eur


# ------------------------------------------------------------------ the planned calls


def test_the_ensemble_lists_seven_calls_composed_as_a_run_composes_them_without_a_model_call(
    sink: RecordingSink,
) -> None:
    gateway = Untouchable()
    ensemble = _ensemble(gateway)

    calls = ensemble.planned_calls(TARGET)

    assert tuple(call.role for call in calls) == SEVEN_ROLES
    assert gateway.calls == 0
    assert sink.entries == []  # nothing audited
    inputs = inputs_for(TARGET)
    prompts = load_prompts()
    for adapter, call in zip(EnsembleAdapter, calls[:3], strict=True):
        assert call.messages == tuple(adapter_messages(build_template(prompts[adapter]), inputs))
        assert call.schema is CvDocument
    extracted = tuple(gate_messages(EXTRACT_PROMPT, inputs, inputs.cv_document))
    assert [call.messages for call in calls[3:6]] == [extracted] * 3
    assert all(call.schema is ClaimExtraction for call in calls[3:6])
    judged = judge_messages(
        build_judge_template(load_judge_prompt()),
        inputs,
        dict.fromkeys(EnsembleAdapter, inputs.cv_document),
    )
    assert calls[6].messages == tuple(judged) and calls[6].schema is JudgeDecision


def test_a_missing_precondition_is_raised_before_anything() -> None:
    ensemble = _ensemble(Untouchable(), CountingSource(inputs_error=OfferNotScored("no score")))

    with pytest.raises(OfferNotScored):
        ensemble.planned_calls(TARGET)


# ------------------------------------------------------------------ the service


class FixedProjector:
    """Projects ``projected`` for whatever is planned; records each plan."""

    def __init__(
        self, projected: int, spent: int = 0, cap: int = 10_000_000, *, local: bool = False
    ) -> None:
        self.projected = projected
        self.spent = spent
        self.cap = cap
        self.local = local
        self.plans: list[tuple[PlannedCall, ...]] = []

    @property
    def cap_micro_eur(self) -> int:
        return self.cap

    def all_local(self, calls: Sequence[PlannedCall]) -> bool:
        return self.local

    def projected_cost(self, calls: Sequence[PlannedCall]) -> int:
        self.plans.append(tuple(calls))
        return self.projected

    def month_to_date(self) -> int:
        return self.spent


class BrokenLedger(FixedProjector):
    def month_to_date(self) -> int:
        raise StoreError("the ledger could not be read")


PLAN = tuple(_call(role) for role in SEVEN_ROLES)


class Runs:
    """Counts the runs; answers a stored run."""

    def __init__(self) -> None:
        self.ran: list[Offer] = []

    def __call__(self, found: Offer) -> EnsembleRecord:
        self.ran.append(found)
        return _stored()


def _service(
    projector: FixedProjector | None,
    runs: Runs,
    adopted: list[tuple[Offer, EnsembleRecord]] | None = None,
) -> EnsembleService:
    return EnsembleService(
        lambda ref: TARGET,
        runs,
        lambda offer_id: None,
        plan=lambda found: PLAN,
        projector=projector,
        adopt=None if adopted is None else (lambda found, record: adopted.append((found, record))),
    )


def test_a_rerun_within_the_cap_runs_and_is_audited_with_its_projection(
    sink: RecordingSink,
) -> None:
    runs = Runs()
    projector = FixedProjector(40_000, spent=1_000_000)

    found, record = _service(projector, runs).rerun(4)

    assert found == TARGET and record == _stored()
    assert runs.ran == [TARGET]
    assert projector.plans == [PLAN]
    [entry] = sink.by_event(RERUN_REQUESTED_EVENT)
    assert entry.actor == "bruno"
    assert entry.offer_id == TARGET.id
    assert entry.cost_micro_eur == 40_000
    assert entry.status == "requested"
    assert entry.component.value == "ensemble"
    assert entry.payload == {"display_no": TARGET.display_no}


def test_a_rerun_whose_projection_breaches_the_cap_runs_nothing(sink: RecordingSink) -> None:
    runs = Runs()
    adopted: list[tuple[Offer, EnsembleRecord]] = []
    service = _service(FixedProjector(500_001, spent=9_500_000), runs, adopted)

    with pytest.raises(CostCapExceeded) as raised:
        service.rerun(4)

    assert runs.ran == [] and adopted == []
    assert (raised.value.month_to_date, raised.value.projection, raised.value.cap) == (
        9_500_000,
        500_001,
        10_000_000,
    )
    [entry] = sink.by_event(RERUN_REQUESTED_EVENT)
    assert entry.status == "cost_cap"
    service._projector = FixedProjector(0)  # noqa: SLF001 - the cap was raised meanwhile
    service.rerun(4)  # the Offer's slot was released: a later re-run runs
    assert runs.ran == [TARGET]


def test_an_all_local_rerun_runs_though_the_month_is_over_its_cap(sink: RecordingSink) -> None:
    runs = Runs()

    _service(FixedProjector(0, spent=12_000_000, local=True), runs).rerun(4)

    assert runs.ran == [TARGET]
    assert sink.by_event(RERUN_REQUESTED_EVENT)[0].status == "requested"


def test_a_rerun_hands_its_new_run_to_the_adoption_path() -> None:
    adopted: list[tuple[Offer, EnsembleRecord]] = []

    _service(FixedProjector(0), Runs(), adopted).rerun(4)

    assert adopted == [(TARGET, _stored())]


def test_an_adoption_that_raises_still_answers_the_stored_run(sink: RecordingSink) -> None:
    def broken(found: Offer, record: EnsembleRecord) -> None:
        raise StoreError("the adaptation could not be written")

    service = EnsembleService(
        lambda ref: TARGET,
        Runs(),
        lambda offer_id: None,
        plan=lambda found: PLAN,
        projector=FixedProjector(0),
        adopt=broken,
    )

    assert service.rerun(4) == (TARGET, _stored())
    [entry] = sink.by_event(FALLBACK_EVENT)
    assert entry.status == "not_recorded" and entry.level == "error"
    assert entry.payload is not None and entry.payload["run_id"] == str(RUN_ID)
    assert "could not be written" not in sink.dumps()


def test_without_a_projection_a_rerun_is_refused_and_audited(sink: RecordingSink) -> None:
    runs = Runs()

    with pytest.raises(EstimateUnavailable):
        _service(None, runs).rerun(4)

    assert runs.ran == []
    [entry] = sink.by_event(RERUN_REQUESTED_EVENT)
    assert entry.status == "unestimable" and entry.cost_micro_eur is None


def test_a_projection_that_fails_on_a_hosted_plan_refuses_the_rerun_audited(
    sink: RecordingSink,
) -> None:
    runs = Runs()

    with pytest.raises(StoreError):
        _service(BrokenLedger(10_000), runs).rerun(4)

    assert runs.ran == []
    [entry] = sink.by_event(RERUN_REQUESTED_EVENT)
    assert entry.status == "unestimable"


def test_a_projection_that_fails_on_a_local_plan_runs_unchecked(sink: RecordingSink) -> None:
    runs = Runs()

    _service(BrokenLedger(0, local=True), runs).rerun(4)

    assert runs.ran == [TARGET]
    [entry] = sink.by_event(RERUN_REQUESTED_EVENT)
    assert entry.status == "unestimated" and entry.cost_micro_eur is None


def test_without_pricing_a_hosted_plan_is_refused_and_a_local_one_runs(
    sink: RecordingSink,
) -> None:
    hosted, local = Runs(), Runs()

    def service(config: ModelConfig, runs: Runs) -> EnsembleService:
        return EnsembleService(
            lambda ref: TARGET,
            runs,
            lambda offer_id: None,
            plan=lambda found: PLAN,
            projector=CostProjection(config, None, InMemoryLedger()),
        )

    with pytest.raises(EstimateUnavailable):
        service(routing(_hosted(LlmRole.JUDGE.value)), hosted).rerun(4)
    service(routing(), local).rerun(4)

    assert hosted.ran == [] and local.ran == [TARGET]
    statuses = [entry.status for entry in sink.by_event(RERUN_REQUESTED_EVENT)]
    assert statuses == ["unestimable", "unestimated"]


def test_a_rerun_is_refused_while_a_run_of_the_offer_is_in_progress() -> None:
    entered, release = threading.Event(), threading.Event()

    def slow(found: Offer) -> EnsembleRecord:
        entered.set()
        release.wait(5.0)
        return _stored()

    service = EnsembleService(
        lambda ref: TARGET,
        slow,
        lambda offer_id: None,
        plan=lambda found: PLAN,
        projector=FixedProjector(0),
    )
    first = threading.Thread(target=service.run, args=(4,))
    first.start()
    try:
        assert entered.wait(5.0)
        with pytest.raises(EnsembleBusy):
            service.rerun(4)
    finally:
        release.set()
        first.join(5.0)


def test_the_estimate_projects_the_plan_against_the_month() -> None:
    projector = FixedProjector(40_000, spent=1_800_000)

    found, estimate = _service(projector, Runs()).estimate(4)

    assert found == TARGET
    assert estimate == EnsembleEstimate(
        projected_micro_eur=40_000, spent_micro_eur=1_800_000, cap_micro_eur=10_000_000
    )


def test_the_estimate_says_when_the_plan_is_local() -> None:
    _, estimate = _service(FixedProjector(0, local=True), Runs()).estimate(4)

    assert estimate.local


def test_the_estimate_needs_a_projection() -> None:
    with pytest.raises(EstimateUnavailable):
        _service(None, Runs()).estimate(4)


def test_the_estimate_through_the_real_ensemble_and_projection_calls_no_model() -> None:
    gateway = Untouchable()
    ensemble = _ensemble(gateway)
    projection = CostProjection(
        routing(_hosted(LlmRole.JUDGE.value)), load_pricing(), InMemoryLedger()
    )
    service = EnsembleService(
        lambda ref: TARGET,
        Runs(),
        lambda offer_id: None,
        plan=ensemble.planned_calls,
        projector=projection,
    )

    _, estimate = service.estimate(4)

    assert gateway.calls == 0
    assert estimate.projected_micro_eur > 0 and not estimate.local


def test_a_scripted_judge_is_never_reached_by_the_estimate() -> None:
    judge = ScriptedJudge()

    _ensemble(judge).planned_calls(TARGET)

    assert judge.calls == []
