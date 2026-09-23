"""The audit envelope (AD-18): a fixed core, an open ``payload`` and a private ``detail``.

``payload`` is what stdout shows next to the core fields, so it holds only short scalars and
flat lists of them. ``detail`` goes to the encrypted audit row only, never to stdout; that is
where short summaries and rationales belong. Offer text, CV content and drafted answers are
never emitted anywhere: only their :func:`propulse.domain.hashing.short_hash`.
"""

import json
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from propulse.domain.components import Component

Level = Literal["debug", "info", "warning", "error"]
Actor = Literal["system", "bruno"]
Scalar = str | int | float | bool | None
PayloadValue = Scalar | tuple[Scalar, ...]
PayloadInput = Scalar | list[Scalar] | tuple[Scalar, ...]

EVENT_PATTERN: Final = r"^[a-z_]+(\.[a-z_]+)+$"
HASH_PATTERN: Final = r"^[0-9a-f]{16}$"
TIMESTAMP_PATTERN: Final = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"
PAYLOAD_KEY_PATTERN: Final = r"^[A-Za-z_][A-Za-z0-9_]*$"
MAX_TEXT_LENGTH: Final = 200
UUID_VERSION: Final = 7

ShortHash = Annotated[str, Field(pattern=HASH_PATTERN)]
ShortText = Annotated[str, Field(max_length=MAX_TEXT_LENGTH)]
SQLITE_INTEGER_MAX: Final = 2**63 - 1
NonNegative = Annotated[StrictInt, Field(ge=0, le=SQLITE_INTEGER_MAX)]

_PAYLOAD_KEY: Final = re.compile(PAYLOAD_KEY_PATTERN)


_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MS: Final = timedelta(milliseconds=1)


def _require_aware(moment: datetime) -> None:
    """Reject a naive datetime: the envelope's times are always UTC."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("the clock must return a timezone-aware datetime")


def unix_ms(moment: datetime) -> int:
    """Return ``moment`` in whole Unix milliseconds, with exact integer arithmetic.

    Args:
        moment: A timezone-aware datetime.

    Returns:
        Milliseconds since the Unix epoch, truncated like :func:`format_timestamp`.

    Raises:
        ValueError: ``moment`` is naive.
    """
    _require_aware(moment)
    return (moment - _EPOCH) // _ONE_MS


def format_timestamp(moment: datetime) -> str:
    """Render ``moment`` as UTC ISO-8601 with millisecond precision and a trailing ``Z``.

    Args:
        moment: A timezone-aware datetime.

    Returns:
        For example ``2026-09-23T08:15:30.123Z``.

    Raises:
        ValueError: ``moment`` is naive.
    """
    _require_aware(moment)
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _check_scalar(key: str, value: object) -> Scalar:
    """Accept one payload scalar, or raise naming only the key and the offending type."""
    if value is None:
        return None
    if isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"payload[{key!r}] must be a finite number")
        return value
    if isinstance(value, str):
        if len(value) > MAX_TEXT_LENGTH:
            raise ValueError(f"payload[{key!r}] is longer than {MAX_TEXT_LENGTH} characters")
        return value
    raise ValueError(f"payload[{key!r}] holds a {type(value).__name__}, not a scalar")


def _check_payload(raw: object) -> dict[str, PayloadValue]:
    """Validate a payload and return a copy whose lists are tuples."""
    if not isinstance(raw, Mapping):
        raise ValueError("payload must be a JSON object")
    checked: dict[str, PayloadValue] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _is_payload_key(key):
            raise ValueError("payload keys must be identifiers")
        if isinstance(value, list | tuple):
            checked[key] = tuple(_check_scalar(key, item) for item in value)
        else:
            checked[key] = _check_scalar(key, value)
    return checked


def _is_payload_key(key: str) -> bool:
    """Whether ``key`` is a short ASCII identifier."""
    return len(key) <= MAX_TEXT_LENGTH and _PAYLOAD_KEY.fullmatch(key) is not None


def _check_detail(raw: object) -> dict[str, Any] | None:
    """Validate that ``detail`` is a JSON object, and return a deep, detached copy."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("detail must be a JSON object")
    try:
        _require_string_keys(raw)
        copied = json.loads(json.dumps(dict(raw), allow_nan=False))
    except RecursionError as err:
        raise ValueError("detail is nested too deeply") from err
    except (TypeError, ValueError) as err:
        raise ValueError("detail must be JSON-serialisable, with finite numbers") from err
    if not isinstance(copied, dict):
        raise ValueError("detail must be a JSON object")
    return copied


def _require_string_keys(value: object) -> None:
    """Reject any mapping, at any depth, with a non-string key; JSON would coerce it silently.

    Raises:
        ValueError: A key is not a string.
        RecursionError: ``value`` is nested deeper than the interpreter allows.
    """
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("detail keys must be strings")
            _require_string_keys(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _require_string_keys(item)


class AuditEntry(BaseModel):
    """One audit entry: the fixed core envelope, ``payload`` and the row-only ``detail``.

    Attributes:
        id: A UUIDv7.
        timestamp: UTC ISO-8601 with milliseconds and a trailing ``Z``.
        component: The emitting component.
        level: ``debug``, ``info``, ``warning`` or ``error``.
        event: A dotted lowercase name, for example ``stage.completed``.
        actor: ``system`` or ``bruno``.
        offer_id: The offer concerned, if any.
        run_key: The run this entry belongs to: 16 lowercase hex characters.
        input_hash: A short hash of the inputs.
        output_hash: A short hash of the outputs.
        status: A short outcome label.
        duration_ms: The duration in milliseconds.
        cost_micro_eur: The cost in micro-euros.
        provider: The model provider, for LLM calls.
        model: The model name, for LLM calls.
        payload: Event-specific short scalars, shown on stdout.
        detail: Event-specific summaries and rationales, written to the audit row only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    id: UUID
    timestamp: Annotated[str, Field(pattern=TIMESTAMP_PATTERN)]
    component: Component
    level: Level
    event: Annotated[str, Field(pattern=EVENT_PATTERN)]
    actor: Actor
    offer_id: UUID | None = None
    run_key: ShortHash | None = None
    input_hash: ShortHash | None = None
    output_hash: ShortHash | None = None
    status: ShortText | None = None
    duration_ms: NonNegative | None = None
    cost_micro_eur: NonNegative | None = None
    provider: ShortText | None = None
    model: ShortText | None = None
    payload: dict[str, PayloadValue] = Field(default_factory=dict)
    detail: dict[str, Any] | None = None

    @field_validator("id")
    @classmethod
    def _id_is_uuid7(cls, value: UUID) -> UUID:
        if value.version != UUID_VERSION:
            raise ValueError("id must be a UUIDv7")
        return value

    @field_validator("payload", mode="before")
    @classmethod
    def _payload_is_flat(cls, value: object) -> dict[str, PayloadValue]:
        return _check_payload({} if value is None else value)

    @field_validator("detail", mode="before")
    @classmethod
    def _detail_is_json(cls, value: object) -> dict[str, Any] | None:
        return _check_detail(value)

    def stdout_line(self) -> str:
        """Render the one stdout JSON line: the envelope and ``payload``, never ``detail``."""
        public = self.model_dump(mode="json", exclude={"detail"})
        return json.dumps(public, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
