"""Test doubles for the adaptation (stories 3.1, 3.4): stores, an exporter, a gateway by role."""

import json
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import BaseModel, TypeAdapter

from propulse.domain.adaptation import Adaptation, NewAdaptation, NewRejection, Rejection
from propulse.domain.claim_diff import (
    ClaimExtraction,
    ExtractedClaim,
    NumberedItem,
    numbered_items,
)
from propulse.domain.claims import derive_claims, position_employers
from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.cv_fidelity import normalise
from propulse.domain.export import ExportResult
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer, TargetLanguage
from propulse.domain.prefill import CvFormat
from propulse.domain.scoring import NewOfferScore
from propulse.observability import format_timestamp
from propulse.ports.errors import ExportFailed, StoreError
from propulse.ports.export import Record
from tests.fixtures.answers import faithful_answer_reader, is_answer_extraction
from tests.fixtures.cv.fakes import NoRefusals
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.scoring import new_score

ADAPTED_MARKER: Final = "PROPULSE-ADAPTED-MARKER"
"""A string only the adapted CV holds; it must never reach stdout."""
HOST_PATH: Final = "C:\\Users\\alex\\ProPulse\\offers\\{offer_id}\\v{version}\\{name} - CV.docx"


def adapted_document(*, rewrite_header: bool = False) -> CvDocument:
    """The persona's CV as a model might adapt it: bullets reordered, a sentence rephrased.

    Args:
        rewrite_header: The model also rewrote the header, which the stage must undo.
    """
    source = faithful_document()
    first, *rest = source.experience
    reordered = first.model_copy(update={"bullets": tuple(reversed(first.bullets))})
    header = (
        CvHeader(name="Someone Else", headline="Invented", contacts=("fake@example.org",))
        if rewrite_header
        else source.header
    )
    return source.model_copy(
        update={
            "header": header,
            "summary": (f"{ADAPTED_MARKER} Architect of retrieval platforms.",),
            "experience": (reordered, *rest),
        }
    )


def score_in(offer: Offer, language: TargetLanguage = "en") -> NewOfferScore:
    """A Score for ``offer``'s current text whose target language is ``language``.

    Stamped with the text's hash (quick fix QF-2), so it stays current for a hydrated Offer: a
    Score that judged another text no longer lets it be adapted (story 9.1).
    """
    return new_score(offer.id, text=offer).model_copy(update={"target_language": language})


class MemoryAdaptations:
    """An in-memory :class:`AdaptationRepository`."""

    def __init__(self) -> None:
        self.rows: list[Adaptation] = []
        self.fail_add = False

    def add(self, adaptation: NewAdaptation) -> Adaptation:
        if self.fail_add or any(row.run_key == adaptation.run_key for row in self.rows):
            raise StoreError("the run key exists")
        stored = Adaptation(
            **adaptation.model_dump(),
            created_at=format_timestamp(datetime(2026, 9, 24, tzinfo=UTC)),
        )
        self.rows = [*self.rows, stored]
        return stored

    def latest_cached(self, cache_key: str) -> Adaptation | None:
        found = [row for row in self.rows if row.cache_key == cache_key]
        return found[-1] if found else None

    def current(self, offer_id: UUID) -> Adaptation | None:
        found = [row for row in self.rows if row.offer_id == offer_id]
        return found[-1] if found else None


class FakeExporter:
    """Records each export and the versions whose files are placed; fails when told to.

    ``fail`` fails the rendering, before any record; ``fail_place`` fails the rename, inside
    the record. ``files`` maps each placed ``(offer_id, version)`` to its CV; ``restored`` lists
    the versions whose missing files :meth:`restore` wrote. ``template`` is the host path form.
    """

    def __init__(self, *, fail: bool = False, fail_place: bool = False) -> None:
        self.fail = fail
        self.fail_place = fail_place
        self.exported: list[tuple[UUID, CvDocument, TargetLanguage]] = []
        self.versions: list[int] = []
        self.files: dict[tuple[UUID, int], CvDocument] = {}
        self.restored: list[int] = []
        self.template = HOST_PATH
        self.changed: set[CvFormat] = set()

    def host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        return self.template.format(offer_id=offer_id, version=version, name=document.header.name)

    def pdf_host_path(self, offer_id: UUID, version: int, document: CvDocument) -> str:
        return self.host_path(offer_id, version, document).removesuffix(".docx") + ".pdf"

    def exists(self, offer_id: UUID, version: int, document: CvDocument) -> bool:
        return (offer_id, version) in self.files

    def file_hashes(
        self, offer_id: UUID, version: int, document: CvDocument
    ) -> dict[CvFormat, str | None]:
        """The hashes :meth:`export` records, for a placed version; ``changed`` overrides them."""
        if (offer_id, version) not in self.files:
            return {CvFormat.DOCX: None, CvFormat.PDF: None}
        placed = self.files[(offer_id, version)].model_dump_json()
        hashes: dict[CvFormat, str | None] = {
            CvFormat.DOCX: short_hash(placed),
            CvFormat.PDF: short_hash(placed + ".pdf"),
        }
        return {kind: (None if kind in self.changed else value) for kind, value in hashes.items()}

    def export(
        self,
        offer_id: UUID,
        version: int,
        document: CvDocument,
        target_language: TargetLanguage,
        *,
        record: Record | None = None,
    ) -> ExportResult:
        if record is not None and (offer_id, version) in self.files:
            raise ValueError("a record is for a new version only")
        if self.fail:
            raise ExportFailed("the adapted CV could not be written")
        result = ExportResult(
            host_path=self.host_path(offer_id, version, document),
            file_hash=short_hash(document.model_dump_json()),
            pdf_host_path=self.pdf_host_path(offer_id, version, document),
            pdf_file_hash=short_hash(document.model_dump_json() + ".pdf"),
        )
        placed: list[bool] = []

        def place() -> None:
            if self.fail_place:
                raise ExportFailed("the adapted CV could not be written")
            self.files = {**self.files, (offer_id, version): document}
            placed.append(True)

        try:
            if record is None:
                place()
            else:
                record(result, place)
        except BaseException:
            if placed and record is not None:
                key = (offer_id, version)
                self.files = {found: cv for found, cv in self.files.items() if found != key}
            raise
        self.exported.append((offer_id, document, target_language))
        self.versions.append(version)
        return result

    def restore(
        self, offer_id: UUID, version: int, document: CvDocument, target_language: TargetLanguage
    ) -> int:
        if self.fail:
            raise ExportFailed("the adapted CV could not be written")
        if (offer_id, version) in self.files:
            return 0
        self.files = {**self.files, (offer_id, version): document}
        self.restored.append(version)
        return 2


class MemoryRejections:
    """An in-memory :class:`RejectionRepository`."""

    def __init__(self) -> None:
        self.rows: list[Rejection] = []
        self.fail_add = False

    def add(self, rejection: NewRejection) -> Rejection:
        if self.fail_add or any(row.run_key == rejection.run_key for row in self.rows):
            raise StoreError("the run key exists")
        stored = Rejection(
            **rejection.model_dump(),
            created_at=format_timestamp(datetime(2026, 9, 29, tzinfo=UTC)),
        )
        self.rows = [*self.rows, stored]
        return stored

    def latest_cached(self, cache_key: str) -> Rejection | None:
        found = [row for row in self.rows if row.cache_key == cache_key]
        return found[-1] if found else None


def pairing(items: Sequence[NumberedItem], source: CvDocument | None = None) -> ClaimExtraction:
    """What a faithful extractor answers for numbered ``items`` of a CV adapted from ``source``.

    A verbatim item is paired with its own claim; any other item with every claim of its kind
    (for a position, every position whose employer it names), so a rephrased item is paired and
    an item whose numbers the kind lacks still fails.
    """
    cv = faithful_document() if source is None else source
    canonical = derive_claims(cv).claims
    employers = position_employers(cv)
    exact = {normalise(claim.text): claim.fingerprint for claim in canonical}
    claims = []
    for item in items:
        own = exact.get(normalise(item.text))
        sources = (
            (own,)
            if own is not None
            else tuple(
                claim.fingerprint
                for claim in canonical
                if claim.kind is item.kind
                and employers.get(claim.fingerprint, "") in normalise(item.text)
            )
        )
        claims.append(ExtractedClaim(id=item.id, sources=sources))
    return ClaimExtraction(claims=tuple(claims))


def faithful_extraction(output: CvDocument, source: CvDocument | None = None) -> ClaimExtraction:
    """:func:`pairing` of the numbered items of ``output``."""
    return pairing(numbered_items(output), source)


ITEMS_BLOCK: Final = re.compile(r"<items>\n(.*?)\n</items>", re.DOTALL)
_ITEMS: Final = TypeAdapter(tuple[NumberedItem, ...])


def items_of(messages: Sequence[ChatMessage]) -> tuple[NumberedItem, ...]:
    """The numbered items an extractor call carries in its ``<items>`` block."""
    found = ITEMS_BLOCK.search(messages[-1].content)
    assert found is not None
    return _ITEMS.validate_python(json.loads(found.group(1)))


def faithful_extractor(messages: Sequence[ChatMessage]) -> BaseModel:
    """An extractor reply computed from the call: :func:`pairing` of its items.

    A call on drafted answers gets :data:`tests.fixtures.answers.faithful_answer_reader`.
    """
    if is_answer_extraction(messages):
        return faithful_answer_reader(messages)
    return pairing(items_of(messages))


type RoleReply = BaseModel | Exception | Callable[[Sequence[ChatMessage]], BaseModel]


class RoleGateway:
    """Plays back scripted replies per role, and records every call.

    A reply is a document, an error, or a function of the call's messages. A role's last
    scripted reply keeps answering every later call.
    """

    def __init__(self, replies: dict[LlmRole, list[RoleReply]] | None = None) -> None:
        self.replies: dict[LlmRole, list[RoleReply]] = dict(replies or {})
        self.calls: list[tuple[LlmRole, list[ChatMessage], type[BaseModel], float, str | None]] = []
        self.meter = NoRefusals()

    def script(self, role: LlmRole, *replies: RoleReply) -> None:
        self.replies = {**self.replies, role: [*self.replies.get(role, []), *replies]}

    def roles(self) -> list[LlmRole]:
        return [call[0] for call in self.calls]

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        self.calls.append((role, list(messages), schema, timeout_s, run_key))
        queue = self.replies[role]
        reply = queue[0] if len(queue) == 1 else queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        answer = reply(messages) if callable(reply) else reply
        return schema.model_validate(answer.model_dump())

    def close(self) -> None:
        return None
