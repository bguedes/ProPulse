"""Test doubles for the CV import: a scripted gateway, an in-memory repository, a clock."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel

from propulse.domain.inputs import AddOutcome, InputVersion, NewInputVersion
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.observability import AuditEntry, format_timestamp

FIXTURES: Final = Path(__file__).resolve().parent
DOCX_FIXTURE: Final = FIXTURES / "alex_example.docx"
PDF_FIXTURE: Final = FIXTURES / "alex_example.pdf"
CALL_BUDGET_S: Final = 900.0
"""The stage's per-call budget in tests; production derives it from the ``CV_IMPORTER`` row."""

type Reply = BaseModel | Exception


class NoRefusals:
    """A gateway meter's refusal record that never refused a call (story 2.7)."""

    def blocked(self, month: str | None = None) -> bool:
        return False


class FakeGateway:
    """Plays back scripted documents or errors, and records every call."""

    def __init__(self, *replies: Reply) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[LlmRole, list[ChatMessage], type[BaseModel], float]] = []
        self.closed = False
        self.meter = NoRefusals()

    def script(self, *replies: Reply) -> None:
        self.replies = [*self.replies, *replies]

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        self.calls.append((role, list(messages), schema, timeout_s))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return schema.model_validate(reply.model_dump())

    def close(self) -> None:
        self.closed = True


class MemoryInputs:
    """An in-memory :class:`InputsRepository`."""

    def __init__(self) -> None:
        self.versions: list[InputVersion] = []
        self.flags: dict[str, bool] = {}

    def add_version(self, new: NewInputVersion) -> AddOutcome:
        latest = self.current()
        if latest is not None and latest.source_hash == new.source_hash:
            return AddOutcome(version=latest, created=False)
        version = InputVersion(
            **new.model_dump(),
            version=len(self.versions) + 1,
            imported_at=format_timestamp(datetime(2026, 9, 23, tzinfo=UTC)),
        )
        self.versions = [*self.versions, version]
        return AddOutcome(version=version, created=True)

    def current(self) -> InputVersion | None:
        return self.versions[-1] if self.versions else None

    def get(self, version: int) -> InputVersion | None:
        return next((item for item in self.versions if item.version == version), None)

    def set_required(self, fingerprint: str, required: bool) -> None:
        self.flags = {**self.flags, fingerprint: required}

    def requirements(self) -> dict[str, bool]:
        return dict(self.flags)


class Clock:
    """A monotonic clock that moves only when told, from ``start``."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class RecordingSink:
    """Keeps every audit entry."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)

    def events(self) -> list[str]:
        return [entry.event for entry in self.entries]

    def by_event(self, event: str) -> list[AuditEntry]:
        return [entry for entry in self.entries if entry.event == event]

    def dumps(self) -> Any:  # noqa: ANN401 - for substring checks
        return "\n".join(entry.model_dump_json() for entry in self.entries)
