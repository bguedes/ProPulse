"""Test doubles for scoring: in-memory criteria, Scores and ledger, and ready-made inputs."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from propulse.domain.claims import derive_claims
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.domain.offers import MANUAL_SOURCE, Offer, fingerprint
from propulse.domain.profile import derive_profile
from propulse.domain.scorable import has_insufficient_text, score_matches_text, text_hash
from propulse.domain.scoring import (
    Criteria,
    CriteriaVersion,
    NewOfferScore,
    OfferScore,
    ScorerOutput,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError
from tests.fixtures.cv.persona import faithful_document

SEEN_AT: Final = "2026-09-24T08:00:00.000Z"
NOW: Final = datetime(2026, 9, 25, 8, 0, tzinfo=UTC)
CRITERIA: Final = Criteria(
    locations=("Paris region",),
    work_arrangements=("hybrid", "remote"),
    remote_regions=("Europe",),
    working_languages=("en", "fr"),
    seniority="senior",
    must_haves=("RAG", "generative AI"),
)


def criteria_version(version: int = 1, criteria: Criteria = CRITERIA) -> CriteriaVersion:
    return CriteriaVersion(version=version, created_at=SEEN_AT, criteria=criteria)


def cv_version(version: int = 1) -> InputVersion:
    document = faithful_document()
    return InputVersion(
        version=version,
        imported_at=SEEN_AT,
        source_hash=f"{version:016x}",
        cv_document=document,
        claim_set=derive_claims(document),
        profile=derive_profile(document),
    )


def offer(
    display_no: int = 1,
    *,
    title: str = "Solution Architect",
    description: str | None = "We build RAG platforms.",
    first_seen_at: str = SEEN_AT,
) -> Offer:
    return Offer(
        id=uuid7(),
        display_no=display_no,
        source=MANUAL_SOURCE,
        native_id=f"https://example.com/{display_no}",
        title=title,
        company="Example Corp",
        location="Paris",
        listing_url=f"https://example.com/{display_no}",
        snippet="We build RAG platforms.",
        fingerprint=fingerprint("Example Corp", title, "Paris"),
        hydration="pasted",
        description=description,
        first_seen_at=first_seen_at,
    )


def output(**changes: object) -> ScorerOutput:
    fields: dict[str, object] = {
        "score": 88,
        "rationale": "Matches RAG and generative AI in Paris, hybrid; misses nothing major.",
        "matched": ["RAG", "Paris hybrid"],
        "missed": [],
        "required_languages": ["en"],
        "offer_language": "en",
    }
    return ScorerOutput.model_validate({**fields, **changes})


class MemoryCriteria:
    """An in-memory :class:`CriteriaRepository`."""

    def __init__(self, *versions: Criteria) -> None:
        self.versions: list[CriteriaVersion] = []
        for criteria in versions:
            self.add(criteria)

    def add(self, criteria: Criteria) -> CriteriaVersion:
        version = criteria_version(len(self.versions) + 1, criteria)
        self.versions = [*self.versions, version]
        return version

    def current(self) -> CriteriaVersion | None:
        return self.versions[-1] if self.versions else None


class MemoryScores:
    """An in-memory :class:`ScoreRepository`; it knows the Offers to list the unscored."""

    def __init__(self, offers: Iterable[Offer] = ()) -> None:
        self.rows: list[OfferScore] = []
        self.offers = list(offers)
        self.criteria_version = 1
        self.cv_version = 1

    def add(self, score: NewOfferScore) -> OfferScore:
        if any(row.run_key == score.run_key for row in self.rows):
            raise StoreError("the run key exists")
        stored = OfferScore(
            **score.model_dump(), created_at=format_timestamp(datetime(2026, 9, 24, tzinfo=UTC))
        )
        self.rows = [*self.rows, stored]
        return stored

    def latest_cached(self, cache_key: str) -> OfferScore | None:
        found = [row for row in self.rows if row.cache_key == cache_key]
        return found[-1] if found else None

    def current(self, offer_ids: Iterable[UUID]) -> dict[UUID, OfferScore]:
        wanted = set(offer_ids)
        return {row.offer_id: row for row in self.rows if row.offer_id in wanted}

    def stale_or_unscored(self) -> list[UUID]:
        """Unscored, or scored with a version other than ``criteria_version`` / ``cv_version``.

        Like the store (quick fix QF-2): an Offer with too little text to score is left out, and
        one whose latest Score judged another text is stale.
        """
        latest = {row.offer_id: row for row in self.rows}
        ordered = sorted(self.offers, key=lambda item: item.display_no)
        return [
            item.id
            for item in ordered
            if not has_insufficient_text(item)
            and (
                item.id not in latest
                or latest[item.id].criteria_version != self.criteria_version
                or latest[item.id].cv_version != self.cv_version
                or not score_matches_text(item, latest[item.id].text_hash)
            )
        ]


class MemoryLedger:
    """Records the cache hits a stage reports."""

    def __init__(self) -> None:
        self.cache_hits: list[tuple[str, str, str]] = []

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        self.cache_hits.append((role, run_key, original_run_key))

    def month_to_date(self, month: str) -> int:
        return 0

    def record(self, entry: object) -> None:
        return None

    def breakdown(self, month: str) -> tuple[()]:
        return ()


def new_score(
    offer_id: UUID, score: int = 80, key: str | None = None, *, text: Offer | None = None
) -> NewOfferScore:
    """A Score row; with ``text``, stamped with that Offer's text hash as the stage does (QF-2).

    Without ``text`` it is a row stored before quick fix QF-2: current only while the Offer it
    scores has no description.
    """
    run = key or short_hash(str(uuid7()))
    return NewOfferScore(
        run_key=run,
        cache_key=run,
        offer_id=offer_id,
        score=score,
        rationale="PROPULSE-RATIONALE-7f1: matches RAG.",
        matched=("RAG",),
        missed=(),
        required_languages=("en",),
        target_language="en",
        prompt_version="0" * 16,
        criteria_version=1,
        cv_version=1,
        text_hash=None if text is None else text_hash(text),
    )
