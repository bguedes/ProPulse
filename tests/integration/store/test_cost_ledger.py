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
from propulse.domain.cost import CostEntry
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


@pytest.mark.parametrize("call", ["month_to_date", "record", "breakdown"])
def test_an_unmigrated_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    unmigrated = StoreCostLedger(StoreSessions(make_engine()))
    action = {
        "month_to_date": lambda: unmigrated.month_to_date("2026-09"),
        "record": lambda: unmigrated.record(_entry()),
        "breakdown": lambda: unmigrated.breakdown("2026-09"),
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
