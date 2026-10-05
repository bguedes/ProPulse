"""Test doubles for the drafted answers (story 3.8): stores, a drafter reply, a stage builder."""

import json
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from propulse.domain.answers import (
    AnswerDraft,
    AnswerEdit,
    DraftOutput,
    DraftOutputAnswer,
    NewAnswerDraft,
)
from propulse.domain.applications import Application
from propulse.domain.claim_diff import SentenceClaim, SentenceExtraction, SentenceItem
from propulse.domain.llm import ChatMessage
from propulse.domain.offers import Offer
from propulse.observability import format_timestamp
from propulse.pipeline.field_lists import ANTICIPATED, FieldLists
from propulse.pipeline.stages.answers import AnswersStage
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.errors import StoreError
from tests.fixtures.cv.fakes import MemoryInputs
from tests.fixtures.scoring import CRITERIA, MemoryCriteria, MemoryLedger, cv_version

ANSWER_MARKER: Final = "PROPULSE-ANSWER-MARKER"
"""A string only a drafted answer holds; it must never reach an entry or stdout."""
EN_TEXT: Final = (
    f"{ANSWER_MARKER} I have designed retrieval platforms for the teams of this company. "
    "The role asks for the work that I have done in my last position."
)
FR_TEXT: Final = (
    f"{ANSWER_MARKER} J'ai conçu des plateformes de recherche pour les équipes de cette "
    "entreprise. Le poste demande le travail que j'ai fait dans mon dernier poste."
)
TONE_DIRTY: Final = EN_TEXT + " I am passionate about it."
ANSWER_CHAIN: Final = "c" * 16
ANSWER_BUDGET: Final = 180.0
ANSWER_EXTRACTOR_CHAIN: Final = "e" * 16
ANSWER_EXTRACTOR_BUDGET: Final = 120.0
SENTENCES_BLOCK: Final = re.compile(r"<sentences>\n(.*?)\n</sentences>", re.DOTALL)
CANONICAL_BLOCK: Final = re.compile(r"<canonical>\n(.*?)\n</canonical>", re.DOTALL)
_SENTENCES: Final = TypeAdapter(tuple[SentenceItem, ...])
FIELDS_BLOCK: Final = re.compile(r"<fields>\n(.*?)\n</fields>", re.DOTALL)
LANGUAGE_BLOCK: Final = re.compile(r"<target_language>\n(.*?)\n</target_language>")
START: Final = datetime(2026, 9, 30, 8, 0, tzinfo=UTC)


class Ticks:
    """A shared clock: each reading is one millisecond after the previous one."""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        return format_timestamp(START + timedelta(milliseconds=self.count))


TICKS: Final = Ticks()


def fields_of(messages: Sequence[ChatMessage]) -> list[str]:
    """The field labels a drafter call carries in its ``<fields>`` block."""
    for message in messages:
        found = FIELDS_BLOCK.search(message.content)
        if found is not None:
            return [item["field"] for item in json.loads(found.group(1))]
    raise AssertionError("no <fields> block")


def language_of(messages: Sequence[ChatMessage]) -> str:
    """The target language a drafter call carries."""
    for message in messages:
        found = LANGUAGE_BLOCK.search(message.content)
        if found is not None:
            return found.group(1)
    raise AssertionError("no <target_language> block")


def drafter(
    text: Callable[[str, str], str] | None = None, *, skip: frozenset[str] = frozenset()
) -> Callable[[Sequence[ChatMessage]], BaseModel]:
    """A drafter reply answering every field of the call but ``skip``.

    Args:
        text: The answer to a field label in a language; a clean one in that language by
            default.
        skip: The labels left unanswered.
    """

    def answer(field: str, language: str) -> str:
        if text is not None:
            return text(field, language)
        return FR_TEXT if language == "fr" else EN_TEXT

    def reply(messages: Sequence[ChatMessage]) -> BaseModel:
        language = language_of(messages)
        return DraftOutput(
            answers=tuple(
                DraftOutputAnswer(field=field, text=answer(field, language))
                for field in fields_of(messages)
                if field not in skip
            )
        )

    return reply


def is_answer_extraction(messages: Sequence[ChatMessage]) -> bool:
    """Whether an extractor call reads drafted answers (a ``<sentences>`` block)."""
    return SENTENCES_BLOCK.search(messages[-1].content) is not None


def sentences_of(messages: Sequence[ChatMessage]) -> tuple[SentenceItem, ...]:
    """The numbered sentences an answers extractor call carries."""
    found = SENTENCES_BLOCK.search(messages[-1].content)
    assert found is not None
    return _SENTENCES.validate_python(json.loads(found.group(1)))


def canonical_of(messages: Sequence[ChatMessage]) -> list[str]:
    """The canonical fingerprints an extractor call carries, in order."""
    found = CANONICAL_BLOCK.search(messages[-1].content)
    assert found is not None
    return [claim["fingerprint"] for claim in json.loads(found.group(1))]


def answer_reader(
    *,
    invented: frozenset[str] = frozenset(),
    not_experience: frozenset[str] = frozenset(),
    skip: frozenset[str] = frozenset(),
    source: str | None = None,
) -> Callable[[Sequence[ChatMessage]], BaseModel]:
    """An answers extractor reply: every sentence an experience claim sourced by a real claim.

    Args:
        invented: Substrings of the sentences read with no source.
        not_experience: Substrings of the sentences read as no experience claim.
        skip: Substrings of the sentences left out of the reply.
        source: The fingerprint every sourced sentence names; the first canonical one by
            default.
    """

    def reply(messages: Sequence[ChatMessage]) -> BaseModel:
        fingerprint = source if source is not None else canonical_of(messages)[0]

        def holds(text: str, marks: frozenset[str]) -> bool:
            return any(mark in text for mark in marks)

        return SentenceExtraction(
            claims=tuple(
                SentenceClaim(
                    id=item.id,
                    experience=not holds(item.text, not_experience),
                    sources=() if holds(item.text, invented | not_experience) else (fingerprint,),
                )
                for item in sentences_of(messages)
                if not holds(item.text, skip)
            )
        )

    return reply


faithful_answer_reader: Final = answer_reader()


class MemoryAnswerDrafts:
    """An in-memory :class:`AnswerDraftRepository`."""

    def __init__(self) -> None:
        self.rows: list[AnswerDraft] = []
        self.fail = False

    def add(self, draft: NewAnswerDraft) -> AnswerDraft:
        if self.fail or any(row.run_key == draft.run_key for row in self.rows):
            raise StoreError("the run key exists")
        stored = AnswerDraft(**draft.model_dump(), created_at=TICKS())
        self.rows = [*self.rows, stored]
        return stored

    def latest_cached(self, cache_key: str) -> AnswerDraft | None:
        if self.fail:
            raise StoreError("the store failed to read the answer drafts")
        found = [row for row in self.rows if row.cache_key == cache_key]
        return found[-1] if found else None

    def current(self, offer_id: UUID) -> AnswerDraft | None:
        if self.fail:
            raise StoreError("the store failed to read the answer drafts")
        found = [row for row in self.rows if row.offer_id == offer_id]
        return found[-1] if found else None


class MemoryAnswerEdits:
    """An in-memory :class:`AnswerEditRepository`."""

    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, str], AnswerEdit] = {}
        self.fail = False

    def for_application(self, application_id: UUID) -> tuple[AnswerEdit, ...]:
        if self.fail:
            raise StoreError("the store failed to read the answer edits")
        mine = [edit for key, edit in self.rows.items() if key[0] == application_id]
        return tuple(sorted(mine, key=lambda edit: edit.field))

    def put(
        self, application_id: UUID, field: str, text: str, *, char_budget: int | None = None
    ) -> AnswerEdit:
        if self.fail:
            raise StoreError("the store failed to write the answer edit")
        edit = AnswerEdit(
            application_id=application_id,
            field=field,
            text=text,
            updated_at=TICKS(),
            char_budget=char_budget,
        )
        self.rows = {**self.rows, (application_id, field): edit}
        return edit

    def clear(self, application_id: UUID, field: str) -> bool:
        if self.fail:
            raise StoreError("the store failed to write the answer edit")
        found = (application_id, field) in self.rows
        self.rows = {key: edit for key, edit in self.rows.items() if key != (application_id, field)}
        return found


class MemoryApplications:
    """An in-memory :class:`ApplicationRepository` over an Offer store's Applications."""

    def __init__(self, applications: dict[UUID, Application] | None = None) -> None:
        self.applications = {} if applications is None else applications
        self.fail = False

    def for_offer(self, offer_id: UUID) -> Application | None:
        if self.fail:
            raise StoreError("the store failed to read the Applications")
        return self.applications.get(offer_id)


def application_of(offer: Offer) -> Application:
    """An ``identified`` Application of ``offer``."""
    return Application(
        id=UUID(int=offer.id.int ^ 1),
        offer_id=offer.id,
        status="identified",  # type: ignore[arg-type]
        created_at=TICKS(),
    )


def build_answers_stage(
    gateway: object,
    adaptations: AdaptationRepository,
    adapt_cache_key: Callable[[Offer], str],
    drafts: MemoryAnswerDrafts | None = None,
    *,
    criteria: MemoryCriteria | None = None,
    ledger: MemoryLedger | None = None,
    inputs: MemoryInputs | None = None,
    prompt: str | None = None,
    extract_prompt: str | None = None,
    extractor_chain: str = ANSWER_EXTRACTOR_CHAIN,
    field_lists: FieldLists = ANTICIPATED,
) -> AnswersStage:
    """An answers stage on in-memory stores, the persona's criteria stated, its CV version 1."""
    if inputs is None:
        inputs = MemoryInputs()
        inputs.versions = [cv_version()]
    return AnswersStage(
        gateway,  # type: ignore[arg-type]
        drafts=MemoryAnswerDrafts() if drafts is None else drafts,
        adaptations=adaptations,
        inputs=inputs,
        criteria=MemoryCriteria(CRITERIA) if criteria is None else criteria,
        ledger=MemoryLedger() if ledger is None else ledger,
        adapt_cache_key=adapt_cache_key,
        call_budget_s=ANSWER_BUDGET,
        chain_version=ANSWER_CHAIN,
        extractor_budget_s=ANSWER_EXTRACTOR_BUDGET,
        extractor_chain_version=extractor_chain,
        prompt=prompt,
        extract_prompt=extract_prompt,
        field_lists=field_lists,
    )
