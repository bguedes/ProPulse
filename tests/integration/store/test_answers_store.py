"""The answers store (story 3.8): append-only drafts cached by run key, one edit per field."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    AnswerDraftRow,
    StoreAnswerDrafts,
    StoreAnswerEdits,
    StoreApplications,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.answers import MAX_EDIT_LENGTH, DraftedAnswer, NewAnswerDraft
from propulse.domain.claim_diff import InventedClaim
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.tone import ToneRule, ToneViolation
from propulse.ports.errors import AnswerDraftsAppendOnlyViolation, StoreError, StoreUnavailable

CLOCK = datetime(2026, 9, 30, 8, 0, tzinfo=UTC)
KEY = "a" * 16
OTHER_KEY = "b" * 16
FIELD = "Cover letter / motivation"
ANSWER = DraftedAnswer(
    field=FIELD,
    text="I designed retrieval platforms.",
    char_budget=2000,
    tone_violations=(ToneViolation(rule=ToneRule.BANNED_PHRASE, phrase="passionate"),),
    language_mismatch="fr",
)


class Ticking:
    """A clock that moves one second per reading."""

    def __init__(self) -> None:
        self.now = CLOCK

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def drafts(sessions: StoreSessions) -> StoreAnswerDrafts:
    return StoreAnswerDrafts(sessions, clock=Ticking())


@pytest.fixture
def edits(sessions: StoreSessions) -> StoreAnswerEdits:
    return StoreAnswerEdits(sessions, clock=Ticking())


def _offer(sessions: StoreSessions, number: int = 1) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=f"https://example.com/{number}",
        title=f"Architect {number}",
        company=f"Corp {number}",
        listing_url=f"https://example.com/{number}",
        snippet="text",
    )
    return (
        StoreOffers(sessions, clock=lambda: CLOCK)
        .add(raw, hydration="pasted", description="text")
        .offer
    )


@pytest.fixture
def stored_offer(sessions: StoreSessions) -> Offer:
    return _offer(sessions)


def _draft(offer: Offer, run_key: str = KEY, cache_key: str = KEY) -> NewAnswerDraft:
    return NewAnswerDraft(
        run_key=run_key,
        cache_key=cache_key,
        offer_id=offer.id,
        target_language="en",
        prompt_version="p" * 16,
        answers=(ANSWER,),
    )


def test_a_draft_round_trips_with_its_flags(drafts: StoreAnswerDrafts, stored_offer: Offer) -> None:
    stored = drafts.add(_draft(stored_offer))

    assert stored.answers == (ANSWER,)
    assert stored.created_at.endswith("Z")
    assert drafts.latest_cached(KEY) == stored
    assert drafts.current(stored_offer.id) == stored
    assert drafts.latest_cached(OTHER_KEY) is None


def test_the_claim_check_round_trips_and_a_legacy_row_reads_as_unchecked(
    drafts: StoreAnswerDrafts, stored_offer: Offer, migrated: Engine
) -> None:
    flagged = ANSWER.model_copy(
        update={
            "invented_claims": (InventedClaim(text="I ran AWS.", reason="no_source"),),
            "claim_check": "flagged",
        }
    )
    stored = drafts.add(_draft(stored_offer).model_copy(update={"answers": (flagged,)}))
    legacy = '[{"field": "Why", "text": "I designed platforms.", "char_budget": 500}]'
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO answer_drafts (id, offer_id, run_key, cache_key, target_language, "
                "prompt_version, answers, created_at) "
                "VALUES ('x', :offer, :key, :key, 'en', 'p', :answers, 't')"
            ),
            {"offer": str(stored_offer.id), "key": OTHER_KEY, "answers": legacy},
        )

    assert drafts.latest_cached(KEY) == stored
    assert stored.answers == (flagged,)
    legacy_draft = drafts.latest_cached(OTHER_KEY)
    assert legacy_draft is not None
    [read] = legacy_draft.answers
    assert (read.claim_check, read.invented_claims) == (None, ())


def test_the_latest_draft_under_a_key_is_the_cached_one(
    drafts: StoreAnswerDrafts, sessions: StoreSessions, stored_offer: Offer
) -> None:
    first = drafts.add(_draft(stored_offer))
    forced = drafts.add(_draft(stored_offer, run_key=OTHER_KEY))
    other = _offer(sessions, 2)
    drafts.add(_draft(other, run_key="c" * 16, cache_key="c" * 16))

    assert drafts.latest_cached(KEY) == forced
    assert drafts.current(stored_offer.id) == forced
    assert first.run_key == KEY


def test_a_run_key_is_written_once(drafts: StoreAnswerDrafts, stored_offer: Offer) -> None:
    drafts.add(_draft(stored_offer))

    with pytest.raises(StoreError):
        drafts.add(_draft(stored_offer))


@pytest.mark.parametrize(
    "statement",
    [
        update(AnswerDraftRow).values(answers="[]"),
        delete(AnswerDraftRow),
        text("INSERT OR REPLACE INTO answer_drafts SELECT * FROM answer_drafts"),
    ],
)
def test_the_drafts_are_append_only(
    drafts: StoreAnswerDrafts, stored_offer: Offer, migrated: Engine, statement: object
) -> None:
    drafts.add(_draft(stored_offer))

    with pytest.raises(AnswerDraftsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


def test_one_edit_per_field_overwritten_then_cleared(
    edits: StoreAnswerEdits, sessions: StoreSessions, stored_offer: Offer
) -> None:
    application = StoreApplications(sessions).for_offer(stored_offer.id)
    assert application is not None
    assert edits.for_application(application.id) == ()

    other = edits.put(application.id, "Why this role", "because")
    first = edits.put(application.id, FIELD, "mine")
    second = edits.put(application.id, FIELD, "mine, again")

    assert edits.for_application(application.id) == (second, other)  # by field
    assert second.updated_at > first.updated_at
    assert edits.clear(application.id, FIELD)
    assert not edits.clear(application.id, FIELD)
    assert edits.for_application(application.id) == (other,)


def test_an_edit_needs_an_application(edits: StoreAnswerEdits) -> None:
    with pytest.raises(StoreError):
        edits.put(uuid7(), FIELD, "mine")


def test_the_0020_downgrade_refuses_while_a_draft_is_stored(
    drafts: StoreAnswerDrafts, stored_offer: Offer, migrated: Engine
) -> None:
    drafts.add(_draft(stored_offer))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0019")

    assert "answer_drafts" in inspect(migrated).get_table_names()


def test_the_0020_downgrade_refuses_while_an_edit_is_stored(
    edits: StoreAnswerEdits, sessions: StoreSessions, stored_offer: Offer, migrated: Engine
) -> None:
    application = StoreApplications(sessions).for_offer(stored_offer.id)
    assert application is not None
    edits.put(application.id, FIELD, "mine")

    with pytest.raises(RuntimeError, match="answer_edits"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0019")


def test_the_0020_downgrade_drops_both_empty_tables(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0019")

    names = inspect(migrated).get_table_names()
    assert "answer_drafts" not in names and "answer_edits" not in names
    assert run_migrations(migrated) == ("0019", "0034")


@pytest.mark.parametrize(
    "call", ["add", "latest_cached", "current", "for_application", "put", "clear"]
)
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], stored_offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StoreSessions(make_engine(tmp_path / "fresh.db"))  # never migrated: no tables
    drafts, edits = StoreAnswerDrafts(fresh), StoreAnswerEdits(fresh)
    with pytest.raises(StoreUnavailable):
        if call == "add":
            drafts.add(_draft(stored_offer))
        elif call == "latest_cached":
            drafts.latest_cached(KEY)
        elif call == "current":
            drafts.current(stored_offer.id)
        elif call == "for_application":
            edits.for_application(uuid7())
        elif call == "put":
            edits.put(uuid7(), FIELD, "x")
        else:
            edits.clear(uuid7(), FIELD)


def test_an_unreadable_row_is_a_store_error(
    drafts: StoreAnswerDrafts,
    edits: StoreAnswerEdits,
    sessions: StoreSessions,
    stored_offer: Offer,
    migrated: Engine,
) -> None:
    application = StoreApplications(sessions).for_offer(stored_offer.id)
    assert application is not None
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO answer_drafts (id, offer_id, run_key, cache_key, target_language, "
                "prompt_version, answers, created_at) "
                "VALUES ('x', :offer, :key, :key, 'en', 'p', 'not json', 't')"
            ),
            {"offer": str(stored_offer.id), "key": KEY},
        )

    with pytest.raises(StoreError, match="could not be read back"):
        drafts.latest_cached(KEY)


@pytest.mark.parametrize("length", [0, MAX_EDIT_LENGTH + 1])
def test_an_edit_text_outside_its_bounds_is_refused_by_the_database(
    sessions: StoreSessions, stored_offer: Offer, migrated: Engine, length: int
) -> None:
    application = StoreApplications(sessions).for_offer(stored_offer.id)
    assert application is not None

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO answer_edits (id, application_id, field, text, updated_at) "
                "VALUES ('y', :application, 'f', :text, 't')"
            ),
            {"application": str(application.id), "text": "x" * length},
        )


def test_the_longest_edit_is_stored(
    edits: StoreAnswerEdits, sessions: StoreSessions, stored_offer: Offer
) -> None:
    application = StoreApplications(sessions).for_offer(stored_offer.id)
    assert application is not None

    stored = edits.put(application.id, FIELD, "é" * MAX_EDIT_LENGTH)

    assert edits.for_application(application.id) == (stored,)
