"""The audit envelope: a fixed core, a flat public payload and a row-only detail."""

import json
import math
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.observability import AuditEntry, format_timestamp
from propulse.observability.envelope import unix_ms

TIMESTAMP = "2026-09-23T08:15:30.123Z"
HASH = "0123456789abcdef"


def _entry(**overrides: Any) -> AuditEntry:  # noqa: ANN401 - test helper
    fields: dict[str, Any] = {
        "id": uuid7(),
        "timestamp": TIMESTAMP,
        "component": Component.SCORER,
        "level": "info",
        "event": "stage.completed",
        "actor": "system",
    }
    return AuditEntry(**{**fields, **overrides})


def test_a_minimal_entry_is_valid_with_an_empty_payload() -> None:
    entry = _entry()

    assert entry.payload == {}
    assert entry.detail is None
    assert entry.offer_id is None


def test_every_optional_field_is_accepted() -> None:
    offer = uuid.uuid4()

    entry = _entry(
        offer_id=offer,
        run_key=HASH,
        input_hash=HASH,
        output_hash="fedcba9876543210",
        status="completed",
        duration_ms=0,
        cost_micro_eur=1250,
        provider="ollama",
        model="qwen3:8b",
    )

    assert entry.offer_id == offer
    assert entry.cost_micro_eur == 1250


def test_the_entry_is_frozen() -> None:
    entry = _entry()

    with pytest.raises(ValidationError):
        entry.level = "error"  # type: ignore[misc]


def test_an_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _entry(offer_text="Senior Data Architect")


def test_the_id_must_be_a_uuid7() -> None:
    with pytest.raises(ValidationError):
        _entry(id=uuid.uuid4())


@pytest.mark.parametrize(
    "timestamp",
    ["2026-09-23T08:15:30Z", "2026-09-23T08:15:30.123+00:00", "2026-09-23 08:15:30.123Z", ""],
)
def test_the_timestamp_must_be_utc_milliseconds_with_z(timestamp: str) -> None:
    with pytest.raises(ValidationError):
        _entry(timestamp=timestamp)


@pytest.mark.parametrize(
    "event",
    ["stage", "Stage.completed", "stage.", ".completed", "stage..completed", "stage.done1", ""],
)
def test_the_event_must_be_a_dotted_lowercase_name(event: str) -> None:
    with pytest.raises(ValidationError):
        _entry(event=event)


@pytest.mark.parametrize("event", ["stage.completed", "store.migrated", "a_b.c_d.e"])
def test_dotted_lowercase_events_are_accepted(event: str) -> None:
    assert _entry(event=event).event == event


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("component", "parser"),
        ("level", "critical"),
        ("actor", "admin"),
        ("run_key", HASH.upper()),
        ("input_hash", HASH[:-1]),
        ("output_hash", HASH + "0"),
        ("duration_ms", -1),
        ("duration_ms", True),
        ("duration_ms", 1.5),
        ("cost_micro_eur", -5),
        ("duration_ms", 2**63),
        ("cost_micro_eur", 2**63),
        ("status", "x" * 201),
        ("provider", "x" * 201),
        ("model", "x" * 201),
        ("offer_id", "not-a-uuid"),
    ],
)
def test_core_fields_are_closed(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _entry(**{field: value})


def test_payload_accepts_scalars_and_flat_lists() -> None:
    payload = {
        "n": 3,
        "ratio": 0.5,
        "ok": True,
        "none": None,
        "label": "x" * 200,
        "ids": [1, "a", None, False],
    }

    entry = _entry(payload=payload)

    assert entry.payload["ids"] == (1, "a", None, False)
    assert entry.payload["ok"] is True
    assert json.loads(entry.stdout_line())["payload"]["ids"] == [1, "a", None, False]


@pytest.mark.parametrize(
    "payload",
    [
        {"summary": "x" * 201},
        {"nested": {"a": 1}},
        {"nested": [[1]]},
        {"nested": [{"a": 1}]},
        {"long_item": ["x" * 201]},
        {"nan": math.nan},
        {"inf": [math.inf]},
        {"bytes": b"raw"},
        {"bad key": 1},
        {"": 1},
        {1: 1},
        ["not", "an", "object"],
    ],
)
def test_payload_rejects_anything_but_short_flat_scalars(payload: object) -> None:
    with pytest.raises(ValueError):
        _entry(payload=payload)


def test_payload_is_copied_from_the_caller() -> None:
    source: dict[str, Any] = {"ids": [1, 2]}
    entry = _entry(payload=source)

    source["ids"].append(3)
    source["new"] = 1

    assert entry.payload == {"ids": (1, 2)}


def test_detail_is_a_detached_json_object() -> None:
    source: dict[str, Any] = {"summary": "Senior Data Architect at Acme", "tags": ["a"]}
    entry = _entry(detail=source)

    source["tags"].append("b")

    assert entry.detail == {"summary": "Senior Data Architect at Acme", "tags": ["a"]}


def test_integers_up_to_sqlite_max_are_accepted() -> None:
    entry = _entry(duration_ms=2**63 - 1, cost_micro_eur=2**63 - 1)

    assert entry.duration_ms == entry.cost_micro_eur == 2**63 - 1


def test_validation_errors_do_not_echo_the_rejected_input() -> None:
    secret = "Senior Data Architect at Acme " + "x" * 171

    with pytest.raises(ValidationError) as raised:
        _entry(payload={"summary": secret})
    with pytest.raises(ValidationError) as raised_status:
        _entry(status=secret)

    assert len(secret) == 201
    assert "Senior Data Architect" not in str(raised.value)
    assert "Senior Data Architect" not in str(raised_status.value)


def _deeply_nested(depth: int) -> dict[str, Any]:
    nested: dict[str, Any] = {}
    for _ in range(depth):
        nested = {"a": nested}
    return nested


@pytest.mark.parametrize(
    "detail",
    [
        {"when": datetime.now(UTC)},
        {"nan": math.nan},
        ["x"],
        {1: "x"},
        {"a": {1: "x"}},
        {"a": [{"b": {2: "x"}}]},
        _deeply_nested(100_000),
    ],
    ids=["datetime", "nan", "list", "int-key", "nested-int-key", "int-key-in-list", "deep"],
)
def test_detail_must_be_a_json_object(detail: object) -> None:
    with pytest.raises(ValueError):
        _entry(detail=detail)


def test_the_stdout_line_never_carries_detail() -> None:
    entry = _entry(detail={"summary": "Senior Data Architect at Acme"}, payload={"n": 1})

    line = entry.stdout_line()

    assert "\n" not in line
    assert "Senior Data Architect" not in line
    parsed = json.loads(line)
    assert line.isascii()
    assert "detail" not in parsed
    assert parsed["id"] == str(entry.id)
    assert parsed["component"] == "scorer"
    assert parsed["payload"] == {"n": 1}


def test_format_timestamp_renders_utc_milliseconds_with_z() -> None:
    moment = datetime(2026, 9, 23, 10, 15, 30, 123999, tzinfo=timezone(timedelta(hours=2)))

    assert format_timestamp(moment) == "2026-09-23T08:15:30.123Z"


def test_a_naive_clock_is_rejected() -> None:
    with pytest.raises(ValueError):
        format_timestamp(datetime(2026, 9, 23))  # noqa: DTZ001 - naive on purpose
    with pytest.raises(ValueError):
        unix_ms(datetime(2026, 9, 23))  # noqa: DTZ001 - naive on purpose


def test_unix_ms_matches_the_formatted_millisecond() -> None:
    moment = datetime(2026, 9, 23, 8, 15, 30, 999999, tzinfo=UTC)
    whole_second = int(datetime(2026, 9, 23, 8, 15, 30, tzinfo=UTC).timestamp())

    assert unix_ms(moment) == whole_second * 1000 + 999
