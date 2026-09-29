"""The cost ledger: append-only rows, integer sums by UTC month, a per-role breakdown."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from propulse.adapters.store import CostLedgerRow, StoreCostLedger, StoreSessions, run_migrations
from propulse.adapters.store.append_only import COST_TRIGGER_MESSAGES
from propulse.adapters.store.migrate import migration_config
from propulse.domain.cost import CostEntry, MonthSpend, Producer
from propulse.domain.llm import LlmRole
from propulse.observability import render_cost_report
from propulse.ports.errors import CostLedgerAppendOnlyViolation, StoreError, StoreUnavailable

MOMENT = datetime(2026, 9, 23, 8, 0, tzinfo=UTC)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def ledger(migrated: Engine) -> StoreCostLedger:
    return StoreCostLedger(StoreSessions(migrated), clock=lambda: MOMENT)


def _entry(
    role: str = "JUDGE", month: str = "2026-09", cost: int = 120_000, **fields: object
) -> CostEntry:
    defaults: dict[str, object] = {
        "occurred_at": MOMENT,
        "month": month,
        "role": role,
        "provider": "anthropic",
        "model": "claude-opus-5",
        "run_key": "0123456789abcdef",
        "input_tokens": 7000,
        "output_tokens": 4000,
        "cost_micro_eur": cost,
    }
    defaults.update(fields)
    return CostEntry.model_validate(defaults)


def test_an_empty_month_is_zero(ledger: StoreCostLedger) -> None:
    assert ledger.month_to_date("2026-09") == 0
    assert ledger.breakdown("2026-09") == ()


def test_entries_sum_as_integers_by_month(ledger: StoreCostLedger) -> None:
    ledger.record(_entry(month="2026-08", cost=9_000_000))
    ledger.record(_entry(cost=120_000))
    ledger.record(_entry(cost=1))

    assert ledger.month_to_date("2026-09") == 120_001
    assert ledger.month_to_date("2026-08") == 9_000_000


def test_a_row_round_trips_every_field(ledger: StoreCostLedger, migrated: Engine) -> None:
    ledger.record(_entry())

    with Session(migrated) as session:
        [row] = session.query(CostLedgerRow).all()
        assert (row.occurred_at, row.month, row.role) == (
            "2026-09-23T08:00:00.000Z",
            "2026-09",
            "JUDGE",
        )
        assert (row.provider, row.model, row.run_key) == (
            "anthropic",
            "claude-opus-5",
            "0123456789abcdef",
        )
        assert (row.input_tokens, row.output_tokens, row.cost_micro_eur) == (7000, 4000, 120_000)
        assert row.cache_hit_of is None
        assert len(row.id) == 36 and row.id[14] == "7"
        stored = session.execute(text("SELECT typeof(cost_micro_eur) FROM cost_ledger")).scalar()
    assert stored == "integer"


def test_the_breakdown_groups_by_role(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("JUDGE", cost=100))
    ledger.record(_entry("JUDGE", cost=50, input_tokens=10, output_tokens=5))
    ledger.record(_entry("SCORER", cost=0, provider="ollama", model="qwen3:14b"))
    ledger.record(_entry("SCORER", month="2026-08", cost=999))

    judge, scorer = ledger.breakdown("2026-09")

    assert (judge.role, judge.calls, judge.cost_micro_eur) == ("JUDGE", 2, 150)
    assert (judge.input_tokens, judge.output_tokens) == (7010, 4005)
    assert (scorer.role, scorer.calls, scorer.cost_micro_eur) == ("SCORER", 1, 0)


def test_a_cache_hit_is_a_zero_cost_entry_referencing_the_original(
    ledger: StoreCostLedger, migrated: Engine
) -> None:
    ledger.record_cache_hit("SCORER", "bbbbbbbbbbbbbbbb", "aaaaaaaaaaaaaaaa")

    with Session(migrated) as session:
        [row] = session.query(CostLedgerRow).all()
    assert (row.run_key, row.cache_hit_of, row.cost_micro_eur) == (
        "bbbbbbbbbbbbbbbb",
        "aaaaaaaaaaaaaaaa",
        0,
    )
    assert (row.provider, row.model, row.month) == (None, None, "2026-09")
    assert ledger.month_to_date("2026-09") == 0
    [spend] = ledger.breakdown("2026-09")
    assert spend.calls == 1


@pytest.mark.parametrize(
    "statement",
    [
        update(CostLedgerRow).values(cost_micro_eur=0),
        delete(CostLedgerRow),
    ],
    ids=["update", "delete"],
)
def test_the_ledger_is_append_only(
    ledger: StoreCostLedger, migrated: Engine, statement: object
) -> None:
    ledger.record(_entry())

    with pytest.raises(CostLedgerAppendOnlyViolation) as raised, Session(migrated) as session:
        session.execute(statement)  # type: ignore[call-overload]
        session.commit()

    assert isinstance(raised.value, StoreError)
    assert str(raised.value) in COST_TRIGGER_MESSAGES
    assert ledger.month_to_date("2026-09") == 120_000


def test_a_replace_cannot_overwrite_an_entry(ledger: StoreCostLedger, migrated: Engine) -> None:
    ledger.record(_entry())
    with Session(migrated) as session:
        row_id = session.query(CostLedgerRow.id).scalar()

    with pytest.raises(CostLedgerAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT OR REPLACE INTO cost_ledger (id, occurred_at, month, role, input_tokens, "
                "output_tokens, cost_micro_eur) VALUES (:id, 'x', '2026-09', 'JUDGE', 0, 0, 0)"
            ),
            {"id": row_id},
        )

    assert ledger.month_to_date("2026-09") == 120_000


def test_a_float_cost_is_refused_by_the_table(migrated: Engine) -> None:
    with pytest.raises(IntegrityError, match="ck_cost_ledger_cost"), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO cost_ledger (id, occurred_at, month, role, input_tokens, "
                "output_tokens, cost_micro_eur) VALUES ('f', 'x', '2026-09', 'JUDGE', 0, 0, 1.5)"
            )
        )


def test_the_month_is_indexed(migrated: Engine) -> None:
    indexes = inspect(migrated).get_indexes("cost_ledger")

    assert [(index["name"], index["column_names"]) for index in indexes] == [
        ("ix_cost_ledger_month", ["month"])
    ]


def test_the_0005_downgrade_refuses_while_spend_is_recorded(
    ledger: StoreCostLedger, migrated: Engine
) -> None:
    ledger.record(_entry())

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0004")

    assert ledger.month_to_date("2026-09") == 120_000


def test_the_0005_downgrade_drops_an_empty_ledger(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0004")

    assert "cost_ledger" not in inspect(migrated).get_table_names()


@pytest.mark.parametrize("call", ["month_to_date", "record", "breakdown", "producer"])
def test_an_unmigrated_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    unmigrated = StoreCostLedger(StoreSessions(make_engine()))
    action = {
        "month_to_date": lambda: unmigrated.month_to_date("2026-09"),
        "record": lambda: unmigrated.record(_entry()),
        "breakdown": lambda: unmigrated.breakdown("2026-09"),
        "producer": lambda: unmigrated.producer("0123456789abcdef", LlmRole.SCORER),
    }[call]

    with pytest.raises(StoreUnavailable):
        action()


def test_an_estimated_entry_keeps_its_flag(ledger: StoreCostLedger, migrated: Engine) -> None:
    ledger.record(_entry(cost=355_288, estimated=True))
    ledger.record(_entry())

    with Session(migrated) as session:
        flags = [row.estimated for row in session.query(CostLedgerRow).all()]
    assert sorted(flags) == [False, True]
    assert ledger.month_to_date("2026-09") == 355_288 + 120_000


def test_the_breakdown_splits_a_role_by_provider(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("JUDGE", cost=100))
    ledger.record(_entry("JUDGE", cost=0, provider="ollama", model="qwen3:14b"))
    ledger.record_cache_hit("JUDGE", "bbbbbbbbbbbbbbbb", "aaaaaaaaaaaaaaaa")

    rows = {
        (spend.role, spend.provider): spend.cost_micro_eur for spend in ledger.breakdown("2026-09")
    }

    assert rows == {("JUDGE", None): 0, ("JUDGE", "anthropic"): 100, ("JUDGE", "ollama"): 0}


@pytest.mark.parametrize(
    ("run_key", "original"),
    [
        ("BBBBBBBBBBBBBBBB", "aaaaaaaaaaaaaaaa"),
        ("bbbbbbbbbbbbbbbb", "short"),
        ("bbbbbbbbbbbbbbbb\n", "aaaaaaaaaaaaaaaa"),
    ],
)
def test_a_cache_hit_needs_two_well_formed_run_keys(
    ledger: StoreCostLedger, run_key: str, original: str
) -> None:
    with pytest.raises(StoreError, match="16 lowercase") as caught:
        ledger.record_cache_hit("SCORER", run_key, original)

    assert caught.value.__cause__ is None
    assert ledger.breakdown("2026-09") == ()


# --------------------------------------------------------------------------- endpoint (2.12)


def test_each_entry_records_its_endpoint_and_the_breakdown_groups_on_it(
    ledger: StoreCostLedger, migrated: Engine
) -> None:
    compatible = {"provider": "openai_compatible", "model": "gpt-x"}
    ledger.record(_entry("SCORER", cost=10, endpoint="openrouter", **compatible))
    ledger.record(_entry("SCORER", cost=20, endpoint="openrouter", **compatible))
    ledger.record(_entry("SCORER", cost=5, endpoint="mistral", **compatible))
    ledger.record(_entry("SCORER", cost=0, provider="lmstudio", model="m"))

    lines = ledger.breakdown("2026-09")

    assert [(line.provider, line.endpoint, line.calls, line.cost_micro_eur) for line in lines] == [
        ("lmstudio", None, 1, 0),
        ("openai_compatible", "mistral", 1, 5),
        ("openai_compatible", "openrouter", 2, 30),
    ]
    with Session(migrated) as session:
        stored = sorted(str(row.endpoint) for row in session.query(CostLedgerRow))
    assert stored == ["None", "mistral", "openrouter", "openrouter"]


def test_the_endpoint_column_cannot_be_updated(ledger: StoreCostLedger, migrated: Engine) -> None:
    ledger.record(_entry(endpoint="openrouter", provider="openai_compatible"))

    with pytest.raises(CostLedgerAppendOnlyViolation), Session(migrated) as session:
        session.execute(update(CostLedgerRow).values(endpoint="elsewhere"))
        session.commit()


def test_the_0008_downgrade_refuses_while_an_endpoint_is_recorded(
    ledger: StoreCostLedger, migrated: Engine
) -> None:
    ledger.record(_entry(endpoint="openrouter", provider="openai_compatible"))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0007")

    columns = [column["name"] for column in inspect(migrated).get_columns("cost_ledger")]
    assert "endpoint" in columns


def test_the_0008_downgrade_drops_the_column_when_no_endpoint_is_recorded(
    ledger: StoreCostLedger, migrated: Engine
) -> None:
    ledger.record(_entry())

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0007")

    columns = [column["name"] for column in inspect(migrated).get_columns("cost_ledger")]
    assert "endpoint" not in columns
    with migrated.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM cost_ledger")).scalar_one() == 1


def test_the_0008_upgrade_keeps_earlier_entries_with_no_endpoint(
    make_engine: Callable[..., Engine],
) -> None:
    engine = make_engine()
    with engine.begin() as connection:
        command.upgrade(migration_config(connection), "0007")
        connection.execute(
            text(
                "INSERT INTO cost_ledger (id, occurred_at, month, role, provider, model, "
                "run_key, input_tokens, output_tokens, cost_micro_eur, cache_hit_of, estimated) "
                "VALUES ('01', '2026-09-01T00:00:00Z', '2026-09', 'SCORER', "
                "'openai_compatible', 'gpt-x', NULL, 10, 5, 42000, NULL, 0)"
            )
        )

    run_migrations(engine)

    with engine.connect() as connection:
        rows = connection.execute(text("SELECT endpoint, cost_micro_eur FROM cost_ledger")).all()
    assert [tuple(row) for row in rows] == [(None, 42000)]
    [line] = StoreCostLedger(StoreSessions(engine)).breakdown("2026-09")
    assert (line.provider, line.endpoint, line.cost_micro_eur) == ("openai_compatible", None, 42000)
    spend = MonthSpend(month="2026-09", spent_micro_eur=42000, cap_micro_eur=10**7, roles=(line,))
    assert render_cost_report(spend)[1:] == [
        "  SCORER openai_compatible 1 calls 10 in 5 out €0.04",
        "by provider",
        "  openai_compatible 1 calls 10 in 5 out €0.04",
    ]


# --------------------------------------------------------------------------- producer (3.9A)

KEY = "0123456789abcdef"
FORCED = "fedcba9876543210"
THIRD = "00000000000000aa"
LATER = datetime(2026, 9, 23, 9, 0, tzinfo=UTC)
LATEST = datetime(2026, 9, 23, 10, 0, tzinfo=UTC)


def _hit(ledger: StoreCostLedger, role: str, key: str, original: str, at: datetime) -> None:
    ledger.record(
        CostEntry(
            occurred_at=at,
            month="2026-09",
            role=role,
            run_key=key,
            cache_hit_of=original,
        )
    )


def test_the_producer_is_the_latest_real_row_of_the_role_under_the_run_key(
    ledger: StoreCostLedger,
) -> None:
    ledger.record(_entry("CV_ADAPTER", provider="ollama", model="first", run_key=KEY))
    ledger.record(
        _entry("CV_ADAPTER", provider="anthropic", model="second", run_key=KEY, occurred_at=LATER)
    )
    ledger.record(_entry("CLAIM_EXTRACTOR", provider="lmstudio", model="other", run_key=KEY))
    ledger.record(_entry("CV_ADAPTER", provider="lmstudio", model="elsewhere", run_key=FORCED))

    assert ledger.producer(KEY, LlmRole.CV_ADAPTER) == Producer(
        provider="anthropic", model="second"
    )
    assert ledger.producer(KEY, LlmRole.CLAIM_EXTRACTOR) == Producer(
        provider="lmstudio", model="other"
    )


def test_the_producer_carries_the_endpoint(ledger: StoreCostLedger) -> None:
    ledger.record(
        _entry("SCORER", provider="openai_compatible", model="gpt-x", endpoint="local-vllm")
    )

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(
        provider="openai_compatible", model="gpt-x", endpoint="local-vllm"
    )


def test_rows_at_the_same_moment_are_ordered_by_their_ids(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", provider="ollama", model="first", run_key=KEY))
    ledger.record(_entry("SCORER", provider="ollama", model="second", run_key=KEY))

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(provider="ollama", model="second")


def test_estimated_rows_and_rows_without_a_model_are_skipped(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", provider="anthropic", model="real", run_key=KEY))
    ledger.record(
        _entry("SCORER", provider="anthropic", model="guess", estimated=True, occurred_at=LATER)
    )
    ledger.record(_entry("SCORER", provider=None, model=None, occurred_at=LATEST))

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(provider="anthropic", model="real")


def test_a_cache_hit_is_followed_once_to_the_call_it_reused(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", provider="anthropic", model="original", run_key=FORCED))
    ledger.record_cache_hit("SCORER", KEY, FORCED)

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(provider="anthropic", model="original")


def test_a_cache_hit_of_its_own_key_finds_the_call_under_it(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", provider="ollama", model="original", run_key=KEY))
    ledger.record_cache_hit("SCORER", KEY, KEY)

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(provider="ollama", model="original")


def test_a_newer_cache_hit_of_an_empty_key_falls_back_to_the_older_real_call(
    ledger: StoreCostLedger,
) -> None:
    ledger.record(_entry("SCORER", provider="lmstudio", model="older", run_key=KEY))
    _hit(ledger, "SCORER", KEY, FORCED, LATER)

    assert ledger.producer(KEY, LlmRole.SCORER) == Producer(provider="lmstudio", model="older")


def test_a_chain_of_cache_hits_is_followed_once_only(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", provider="anthropic", model="far", run_key=THIRD))
    _hit(ledger, "SCORER", FORCED, THIRD, LATER)
    _hit(ledger, "SCORER", KEY, FORCED, LATEST)

    assert ledger.producer(KEY, LlmRole.SCORER) is None
    assert ledger.producer(FORCED, LlmRole.SCORER) == Producer(provider="anthropic", model="far")


def test_no_real_row_of_the_role_means_no_producer(ledger: StoreCostLedger) -> None:
    ledger.record(_entry("SCORER", run_key=KEY))

    assert ledger.producer(KEY, LlmRole.CV_ADAPTER) is None
    assert ledger.producer(FORCED, LlmRole.SCORER) is None
