"""The cost cap: pre-flight count, atomic reservation, ledger recording, one row per matrix case.

Expected amounts are computed from the shipped ``pricing.toml``, never hard-coded in EUR.
"""

import json
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm.anthropic_provider import AnthropicProvider
from propulse.adapters.llm.gateway import COMPLETED_EVENT, FAILED_EVENT, Gateway, ProviderClient
from propulse.adapters.llm.metering import LEDGER_FAILED_EVENT, CostMeter, Reservation
from propulse.config.models import ModelConfig, ModelRow, load_model_config
from propulse.config.pricing import PricingError, load_pricing
from propulse.domain.cost import (
    TokenUsage,
    actual_cost,
    format_eur,
    project_cost,
)
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.observability import AuditEntry
from propulse.ports.errors import (
    CostCapExceeded,
    LlmBudgetSpent,
    LlmSchemaViolation,
    LlmUnavailable,
)
from tests.fixtures.cv.fakes import Clock, RecordingSink
from tests.unit.adapters.llm.support import (
    MESSAGES,
    VALID,
    InMemoryLedger,
    ScriptedProvider,
    Verdict,
)

PRICING = load_pricing()
RATES = PRICING.rates("claude-opus-5")
CAP = PRICING.cap_micro_eur
COUNT = 2000
NOW = datetime(2026, 9, 23, 8, 0, tzinfo=UTC)
MONTH = "2026-09"
RUN_KEY = "0123456789abcdef"


def _cloud_config() -> ModelConfig:
    """The shipped routing, with SCORER sent straight to the cloud row."""
    base = load_model_config()
    rows = dict(base.rows)
    rows["SCORER"] = rows["JUDGE_CLOUD"].model_copy(update={"name": "SCORER"})
    return ModelConfig(rows=rows)


CLOUD_ROW = _cloud_config().for_role(LlmRole.SCORER)
PROJECTION = project_cost(RATES, PRICING.eur_per_usd, COUNT, CLOUD_ROW.max_output_tokens)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _gateway(
    ledger: InMemoryLedger,
    *,
    cloud: ProviderClient,
    local: ProviderClient | None = None,
    config: ModelConfig | None = None,
) -> Gateway:
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: local or ScriptedProvider(),
        Provider.ANTHROPIC: cloud,
    }
    return Gateway(
        config or _cloud_config(),
        providers,
        pricing=PRICING,
        ledger=ledger,
        clock=Clock(),
        now=lambda: NOW,
    )


def _events(sink: RecordingSink, event: str) -> list[AuditEntry]:
    return [entry for entry in sink.entries if entry.event == event]


def test_under_the_cap_the_call_is_sent_and_the_actual_cost_recorded(sink: RecordingSink) -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    cloud = ScriptedProvider(VALID, count=COUNT, usage=usage)
    ledger = InMemoryLedger({MONTH: 2_000_000})
    gateway = _gateway(ledger, cloud=cloud)

    verdict = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30, run_key=RUN_KEY)

    expected = actual_cost(RATES, PRICING.eur_per_usd, usage)
    assert verdict.score == 91
    assert cloud.counts == ["SCORER"]
    assert len(cloud.calls) == 1
    [entry] = ledger.entries
    assert entry.cost_micro_eur == expected != PROJECTION
    assert (entry.role, entry.provider, entry.model) == ("SCORER", "anthropic", "claude-opus-5")
    assert (entry.input_tokens, entry.output_tokens) == (7000, 4000)
    assert (entry.month, entry.run_key, entry.occurred_at) == (MONTH, RUN_KEY, NOW)
    [audit] = sink.entries
    assert audit.event == COMPLETED_EVENT
    assert audit.cost_micro_eur == expected
    assert audit.run_key == RUN_KEY
    assert gateway.meter.reserved == 0


def test_seven_k_in_and_four_k_out_record_about_twelve_cents_not_the_projection() -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    cost = actual_cost(RATES, PRICING.eur_per_usd, usage)

    usd_micro = 7000 * RATES.input_per_mtok + 4000 * RATES.output_per_mtok
    assert cost == round(usd_micro * PRICING.eur_per_usd)
    assert format_eur(cost) == "€0.12"


def test_over_the_cap_nothing_is_sent_and_the_refusal_is_typed_and_final(
    sink: RecordingSink,
) -> None:
    cloud = ScriptedProvider(VALID, VALID, count=COUNT)
    spent = CAP - PROJECTION + 1
    ledger = InMemoryLedger({MONTH: spent})

    with pytest.raises(CostCapExceeded) as caught:
        _gateway(ledger, cloud=cloud).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    refusal = caught.value
    assert (refusal.month_to_date, refusal.projection, refusal.cap) == (spent, PROJECTION, CAP)
    for amount in (spent, PROJECTION, CAP):
        assert format_eur(amount) in str(refusal)
    assert cloud.counts == ["SCORER"]  # counted once, never retried
    assert cloud.calls == []
    assert ledger.entries == []
    [audit] = sink.entries
    assert audit.event == FAILED_EVENT
    assert audit.status == "cost_cap"
    assert audit.cost_micro_eur == 0


def test_exactly_at_the_cap_the_call_is_allowed(sink: RecordingSink) -> None:
    cloud = ScriptedProvider(VALID, count=COUNT)
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION})

    assert (
        _gateway(ledger, cloud=cloud)
        .complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
        .score
        == 91
    )
    assert len(cloud.calls) == 1


class BlockingCloud(ScriptedProvider):
    """A cloud provider whose first request waits until the test releases it."""

    def __init__(self) -> None:
        super().__init__(VALID, VALID, count=COUNT)
        self.entered = threading.Event()
        self.release = threading.Event()

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        self.entered.set()
        assert self.release.wait(timeout=10)
        return super().complete(row, messages, schema, timeout_s, on_usage=on_usage)


def test_two_concurrent_calls_cannot_both_slip_under_the_cap(sink: RecordingSink) -> None:
    cloud = BlockingCloud()
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION - PROJECTION // 2})
    gateway = _gateway(ledger, cloud=cloud)
    outcomes: list[object] = []

    def first() -> None:
        outcomes.append(gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30))

    worker = threading.Thread(target=first)
    worker.start()
    assert cloud.entered.wait(timeout=10)
    assert gateway.meter.reserved == PROJECTION
    try:
        with pytest.raises(CostCapExceeded):
            gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
    finally:
        cloud.release.set()
        worker.join(timeout=10)

    assert outcomes == [Verdict(score=91, rationale="matches RAG and OCI")]
    assert len(cloud.calls) == 1
    assert gateway.meter.reserved == 0


@pytest.mark.parametrize(
    "failure", [LlmUnavailable("HTTP 503", transient=True), RuntimeError("boom")]
)
def test_a_failed_count_refuses_the_call_as_transient_and_sends_nothing(
    sink: RecordingSink, failure: Exception
) -> None:
    cloud = ScriptedProvider(VALID, count=failure)

    with pytest.raises(LlmUnavailable) as caught:
        _gateway(InMemoryLedger(), cloud=cloud).complete(
            LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30
        )

    assert caught.value.transient
    assert "boom" not in str(caught.value)
    assert cloud.calls == []
    assert cloud.counts == ["SCORER"] * (1 + CLOUD_ROW.max_retries)
    assert sink.entries[-1].status == "unavailable"


def test_local_calls_are_never_counted_or_blocked_and_record_zero(sink: RecordingSink) -> None:
    local = ScriptedProvider(VALID, usage=TokenUsage(input_tokens=120, output_tokens=40))
    cloud = ScriptedProvider()
    ledger = InMemoryLedger({MONTH: CAP * 2})

    gateway = _gateway(ledger, cloud=cloud, local=local, config=load_model_config())
    gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert ledger.reads == []
    assert local.counts == []
    [entry] = ledger.entries
    assert (entry.provider, entry.cost_micro_eur) == ("lmstudio", 0)
    assert (entry.input_tokens, entry.output_tokens) == (120, 40)
    assert sink.entries[-1].cost_micro_eur == 0


def test_a_blocked_fallback_carries_the_local_error_as_a_note(sink: RecordingSink) -> None:
    local = ScriptedProvider("{}", "{}", "{}")
    cloud = ScriptedProvider(VALID, count=COUNT)
    ledger = InMemoryLedger({MONTH: CAP})

    with pytest.raises(CostCapExceeded) as caught:
        _gateway(ledger, cloud=cloud, local=local, config=load_model_config()).complete(
            LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30
        )

    notes = " ".join(caught.value.__notes__)
    assert "JUDGE_CLOUD" in notes
    assert "did not match Verdict" in notes
    assert cloud.calls == []
    [audit] = sink.entries
    assert audit.status == "cost_cap"
    assert dict(audit.payload or {})["fallback_used"] is True


def test_a_new_month_ignores_the_previous_months_spend(sink: RecordingSink) -> None:
    cloud = ScriptedProvider(VALID, count=COUNT)
    ledger = InMemoryLedger({"2026-08": CAP * 5})

    _gateway(ledger, cloud=cloud).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert ledger.reads == [MONTH]
    assert len(cloud.calls) == 1


def test_the_reservation_is_released_after_a_failed_request(sink: RecordingSink) -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5)
    cloud = ScriptedProvider(LlmSchemaViolation("cut"), LlmSchemaViolation("cut"), usage=usage)
    ledger = InMemoryLedger()
    gateway = _gateway(ledger, cloud=cloud)

    with pytest.raises(LlmSchemaViolation):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert gateway.meter.reserved == 0
    expected = actual_cost(RATES, PRICING.eur_per_usd, usage)
    assert [entry.cost_micro_eur for entry in ledger.entries] == [expected, expected]
    assert sink.entries[-1].cost_micro_eur == 2 * expected


def test_an_unreadable_ledger_refuses_the_cloud_call(sink: RecordingSink) -> None:
    cloud = ScriptedProvider(VALID, count=COUNT)
    ledger = InMemoryLedger()
    ledger.broken_reads = True

    with pytest.raises(LlmUnavailable, match="cost ledger") as caught:
        _gateway(ledger, cloud=cloud).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert cloud.calls == []


def test_an_unwritable_ledger_keeps_the_paid_reply_and_reports_it(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    cloud = ScriptedProvider(VALID, count=COUNT, usage=usage)
    ledger = InMemoryLedger()
    ledger.broken_writes = True

    verdict = _gateway(ledger, cloud=cloud).complete(
        LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30, run_key=RUN_KEY
    )

    assert verdict.score == 91
    [failure] = _events(sink, LEDGER_FAILED_EVENT)
    assert failure.level == "error"
    assert failure.cost_micro_eur == actual_cost(RATES, PRICING.eur_per_usd, usage)
    assert dict(failure.payload or {}) == {"role": "SCORER", "error_type": "StoreUnavailable"}
    assert json.loads(capsys.readouterr().out.splitlines()[0])["event"] == LEDGER_FAILED_EVENT


@pytest.mark.parametrize("run_key", ["", "ABCDEF0123456789", "0123", "0123456789abcdefg"])
def test_a_malformed_run_key_is_refused_before_anything(sink: RecordingSink, run_key: str) -> None:
    cloud = ScriptedProvider(VALID)

    with pytest.raises(ValueError, match="run_key"):
        _gateway(InMemoryLedger(), cloud=cloud).complete(
            LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30, run_key=run_key
        )

    assert cloud.counts == []
    assert sink.entries == []


def test_the_gateway_refuses_an_unpriced_cloud_model() -> None:
    config = _cloud_config()
    rows = dict(config.rows)
    rows["SCORER"] = rows["SCORER"].model_copy(update={"model": "claude-unpriced"})

    with pytest.raises(PricingError, match="claude-unpriced"):
        _gateway(InMemoryLedger(), cloud=ScriptedProvider(), config=ModelConfig(rows=rows))


def test_over_the_cap_the_only_http_request_is_the_count(sink: RecordingSink) -> None:
    seen: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.url.path)
        return httpx2.Response(200, json={"input_tokens": COUNT})

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    cloud = AnthropicProvider("sk-ant-test", http_client=client)
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION + 1})

    with pytest.raises(CostCapExceeded):
        _gateway(ledger, cloud=cloud).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert seen == ["/v1/messages/count_tokens"]
    assert cloud.requests_sent == 0
    cloud.close()


# --------------------------------------------------------------------------- review fixes


def _with_local_fallback() -> ModelConfig:
    """SCORER on the cloud row, falling back to a local row."""
    base = load_model_config()
    rows = dict(base.rows)
    local = rows["SCORER"].model_copy(update={"name": "SCORER_LOCAL", "fallback": None})
    rows["SCORER"] = rows["JUDGE_CLOUD"].model_copy(
        update={"name": "SCORER", "fallback": "SCORER_LOCAL"}
    )
    rows["SCORER_LOCAL"] = local
    return ModelConfig(rows=rows)


@pytest.mark.parametrize("status", [400, 401])
def test_a_non_transient_count_failure_is_raised_as_is_without_retry_or_fallback(
    sink: RecordingSink, status: int
) -> None:
    rejected = LlmUnavailable(f"anthropic model claude-opus-5 answered HTTP {status}")
    cloud = ScriptedProvider(VALID, count=rejected)
    local = ScriptedProvider(VALID)
    gateway = _gateway(InMemoryLedger(), cloud=cloud, local=local, config=_with_local_fallback())

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert caught.value is rejected
    assert not caught.value.transient
    assert str(caught.value) == f"anthropic model claude-opus-5 answered HTTP {status}"
    assert cloud.counts == ["SCORER"]
    assert cloud.calls == []
    assert local.calls == []
    [audit] = sink.entries
    assert audit.status == "unavailable"


def test_tokens_are_counted_once_per_row_and_reused_on_retry(sink: RecordingSink) -> None:
    cloud = ScriptedProvider(LlmSchemaViolation("cut"), VALID, count=COUNT)

    _gateway(InMemoryLedger(), cloud=cloud).complete(
        LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30
    )

    assert cloud.counts == ["SCORER"]
    assert len(cloud.calls) == 2


def test_an_unwritten_entry_still_counts_and_is_retried(sink: RecordingSink) -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    spend = actual_cost(RATES, PRICING.eur_per_usd, usage)
    cloud = ScriptedProvider(VALID, VALID, VALID, count=COUNT, usage=usage)
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION - spend + 1})
    ledger.broken_writes = True
    gateway = _gateway(ledger, cloud=cloud)

    gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)  # fits: MTD + P <= cap
    assert ledger.entries == []
    assert [e.cost_micro_eur for e in gateway.meter.unrecorded] == [spend]

    with pytest.raises(CostCapExceeded) as caught:  # the read succeeds; the spend still counts
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
    assert caught.value.month_to_date == CAP - PROJECTION + 1
    assert len(_events(sink, LEDGER_FAILED_EVENT)) == 2  # the first write, then its retry

    ledger.broken_writes = False
    ledger.seed[MONTH] = 0
    gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
    assert gateway.meter.unrecorded == ()
    assert [e.cost_micro_eur for e in ledger.entries] == [spend, spend]


def test_a_sent_request_without_usage_is_recorded_at_its_projection(sink: RecordingSink) -> None:
    timeout = LlmUnavailable("anthropic model claude-opus-5 could not be reached", transient=True)
    cloud = ScriptedProvider(timeout, timeout, count=COUNT, unmetered=True)
    ledger = InMemoryLedger()
    gateway = _gateway(ledger, cloud=cloud)

    with pytest.raises(LlmUnavailable):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30, run_key=RUN_KEY)

    assert [(e.estimated, e.cost_micro_eur) for e in ledger.entries] == [(True, PROJECTION)] * 2
    entry = ledger.entries[0]
    assert (entry.input_tokens, entry.output_tokens) == (COUNT, CLOUD_ROW.max_output_tokens)
    assert sink.entries[-1].cost_micro_eur == 2 * PROJECTION
    assert gateway.meter.reserved == 0


def test_an_unexpected_failure_after_sending_is_recorded_as_estimated(
    sink: RecordingSink,
) -> None:
    cloud = ScriptedProvider(RuntimeError("socket gone"), count=COUNT)
    ledger = InMemoryLedger()

    with pytest.raises(LlmUnavailable, match="RuntimeError"):
        _gateway(ledger, cloud=cloud).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    [entry] = ledger.entries
    assert (entry.estimated, entry.cost_micro_eur) == (True, PROJECTION)
    [audit] = sink.entries
    assert audit.cost_micro_eur == PROJECTION


def _meter_bug(*args: object, **kwargs: object) -> int:
    raise RuntimeError("meter bug")


def test_a_failing_estimate_never_hides_the_providers_failure(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = ScriptedProvider(RuntimeError("socket gone"), count=COUNT)
    gateway = _gateway(InMemoryLedger(), cloud=cloud)
    monkeypatch.setattr(gateway.meter, "record_estimate", _meter_bug)

    with pytest.raises(LlmUnavailable, match="RuntimeError") as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert "meter bug" not in str(caught.value)
    [audit] = sink.entries
    assert (audit.event, audit.status) == (FAILED_EVENT, "unavailable")
    assert dict(audit.payload or {})["error_type"] == "RuntimeError"
    assert gateway.meter.reserved == 0


def _emitter_bug(*args: object, **kwargs: object) -> None:
    raise ValueError("emitter bug")


def test_the_meter_records_whatever_the_emitter_does(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = InMemoryLedger()
    ledger.broken_writes = True
    meter = CostMeter(PRICING, ledger, now=lambda: NOW)
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    monkeypatch.setattr(observability, "emit", _emitter_bug)

    cost = meter.record(LlmRole.SCORER, CLOUD_ROW, RUN_KEY, usage)

    assert cost == actual_cost(RATES, PRICING.eur_per_usd, usage)
    assert [entry.cost_micro_eur for entry in meter.unrecorded] == [cost]


def test_the_meter_records_whatever_its_clock_does() -> None:
    ledger = InMemoryLedger()
    meter = CostMeter(PRICING, ledger, now=_broken_clock)
    reservation = Reservation(PROJECTION)

    cost = meter.record_estimate(LlmRole.SCORER, CLOUD_ROW, RUN_KEY, reservation, COUNT)

    assert cost == PROJECTION
    [entry] = ledger.entries
    assert entry.occurred_at.tzinfo is not None
    assert not reservation.held


class RecordThenBlock(ScriptedProvider):
    """Reports its usage, then holds the first request open until released."""

    def __init__(self, usage: TokenUsage) -> None:
        super().__init__(VALID, VALID, count=COUNT, usage=usage)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.first = True

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        text = super().complete(row, messages, schema, timeout_s, on_usage=on_usage)
        if self.first:
            self.first = False
            self.entered.set()
            assert self.release.wait(timeout=10)
        return text


def test_recorded_spend_releases_its_reservation_at_once(sink: RecordingSink) -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    spend = actual_cost(RATES, PRICING.eur_per_usd, usage)
    cloud = RecordThenBlock(usage)
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION - spend})
    gateway = _gateway(ledger, cloud=cloud)

    def first() -> None:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    worker = threading.Thread(target=first)
    worker.start()
    try:
        assert cloud.entered.wait(timeout=10)
        assert gateway.meter.reserved == 0  # the actual cost replaced the reservation
        verdict = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
    finally:
        cloud.release.set()
        worker.join(timeout=10)

    assert verdict.score == 91  # exactly at the cap: the spend is not counted twice
    assert len(ledger.entries) == 2


def test_a_count_that_spends_the_budget_sends_nothing(sink: RecordingSink) -> None:
    clock = Clock()
    cloud = ScriptedProvider(VALID, count=COUNT, clock=clock, count_step=50.0)
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: ScriptedProvider(),
        Provider.ANTHROPIC: cloud,
    }
    gateway = Gateway(
        _cloud_config(), providers, pricing=PRICING, ledger=InMemoryLedger(), clock=clock
    )

    with pytest.raises(LlmUnavailable, match="budget") as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert caught.value.transient
    assert isinstance(caught.value, LlmBudgetSpent)
    assert caught.value.budget_s == 30
    assert cloud.count_timeouts == [30]
    assert cloud.calls == []
    assert gateway.meter.reserved == 0
    [audit] = sink.entries
    assert audit.event == FAILED_EVENT


def test_the_count_gets_the_row_capped_budget(sink: RecordingSink) -> None:
    cloud = ScriptedProvider(VALID, count=COUNT)

    _gateway(InMemoryLedger(), cloud=cloud).complete(
        LlmRole.SCORER, MESSAGES, Verdict, timeout_s=10_000
    )

    assert cloud.count_timeouts == [CLOUD_ROW.timeout_s]


class ExplodingLedger(InMemoryLedger):
    def month_to_date(self, month: str) -> int:
        raise RuntimeError("driver bug")


def _broken_clock() -> datetime:
    raise OSError("clock")


def _fixed_clock() -> datetime:
    return NOW


@pytest.mark.parametrize("broken", ["ledger", "clock"])
def test_any_failure_reading_the_spend_fails_closed(sink: RecordingSink, broken: str) -> None:
    cloud = ScriptedProvider(VALID, count=COUNT)
    ledger = ExplodingLedger() if broken == "ledger" else InMemoryLedger()
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: ScriptedProvider(),
        Provider.ANTHROPIC: cloud,
    }
    gateway = Gateway(
        _cloud_config(),
        providers,
        pricing=PRICING,
        ledger=ledger,
        clock=Clock(),
        now=_broken_clock if broken == "clock" else _fixed_clock,
    )

    with pytest.raises(LlmUnavailable, match="cost ledger") as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert ("RuntimeError" if broken == "ledger" else "OSError") in str(caught.value)
    assert "driver bug" not in str(caught.value)
    assert cloud.calls == []
    [audit] = sink.entries
    assert audit.status == "unavailable"


def test_a_refused_cloud_retry_still_carries_the_local_error(sink: RecordingSink) -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)
    spend = actual_cost(RATES, PRICING.eur_per_usd, usage)
    local = ScriptedProvider("{}", "{}", "{}")
    cloud = ScriptedProvider(LlmSchemaViolation("cloud cut"), VALID, count=COUNT, usage=usage)
    ledger = InMemoryLedger({MONTH: CAP - PROJECTION - spend + 1})
    gateway = _gateway(ledger, cloud=cloud, local=local, config=load_model_config())

    with pytest.raises(CostCapExceeded) as caught:
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    notes = " ".join(caught.value.__notes__)
    assert "after JUDGE failed" in notes
    assert "did not match Verdict" in notes
    assert "cloud cut" not in notes
    assert cloud.counts == ["JUDGE_CLOUD"]
    assert len(cloud.calls) == 1


def test_an_unavailable_fallback_carries_the_local_error(sink: RecordingSink) -> None:
    local = ScriptedProvider("{}", "{}", "{}")
    cloud = ScriptedProvider(count=LlmUnavailable("answered HTTP 401"))
    gateway = _gateway(InMemoryLedger(), cloud=cloud, local=local, config=load_model_config())

    with pytest.raises(LlmUnavailable, match="401") as caught:
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert any("did not match Verdict" in note for note in caught.value.__notes__)


def test_the_cap_refusal_names_the_file_and_the_restart_command() -> None:
    refusal = CostCapExceeded(month_to_date=9_800_000, projection=410_000, cap=10_000_000)

    assert str(refusal) == (
        "the monthly cost cap would be exceeded: €9.80 committed this month (spent, unrecorded "
        "and reserved) plus €0.41 projected is over the €10.00 cap: edit monthly_cap_eur in "
        "propulse/config/pricing.toml, then "
        "restart with `uv run python -m companion start` (which rebuilds the image)"
    )
