"""Quick fix QF-1: the one-time chrome sweep, append-only and reversible markers (0033)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from propulse.adapters.careers import probe_board
from propulse.adapters.store import (
    HiddenOfferRow,
    SettingRow,
    StoreCriteria,
    StoreHiddenOffers,
    StoreOffers,
    StoreResolutions,
    StoreScores,
    StoreSessions,
    run_migrations,
    sweep_digest_chrome,
)
from propulse.adapters.store.append_only import (
    HIDDEN_OFFERS_DELETE_REJECTED,
    HIDDEN_OFFERS_REPLACE_REJECTED,
    HIDDEN_OFFERS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.config.careers import DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT
from propulse.domain.employers import EmployerRegistry
from propulse.domain.hidden import CHROME_SWEEP_KEY, ChromeSweep, NumberedOffer
from propulse.domain.offers import LINKEDIN_SOURCE, MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.registry_proposals import Denylist, ProbeLimits
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.registry_probe import RegistryProber
from propulse.ports.errors import HiddenOffersAppendOnlyViolation
from scripts.export_eval_corpus import read_candidates
from tests.fixtures.registry import MemoryEmployerRegistry, ScriptedFetcher
from tests.unit.adapters.careers.readers import FakeRun

AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
BROADEN = "Élargissez votre recherche"
RECOMMENDED = "Recommandations basées sur votre activité"
DESCRIPTION = "Concevoir des plateformes de donnees et d'IA generative pour des clients. " * 6
SECRET = b"\x07" * 32
MARKER = (
    "INSERT INTO hidden_offers (id, offer_id, action, reason, recorded_at) "
    "VALUES (:id, :offer_id, :action, :reason, '2026-10-05T03:00:00.000Z')"
)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def offers(sessions: StoreSessions) -> StoreOffers:
    return StoreOffers(sessions, clock=lambda: AT)


@pytest.fixture
def hidden(sessions: StoreSessions) -> StoreHiddenOffers:
    return StoreHiddenOffers(sessions, clock=lambda: AT)


def _raw(native_id: str, title: str, company: str, source: str = LINKEDIN_SOURCE) -> RawOffer:
    return RawOffer(
        source=source,
        native_id=native_id,
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}/",
        snippet=f"{title} · {company} · Paris",
    )


def _add(offers: StoreOffers, raw: RawOffer, *, described: bool = False) -> Offer:
    if described:
        return offers.add(raw, hydration="pasted", description=DESCRIPTION).offer
    return offers.add(raw, hydration="snippet_only", description=None).offer


def _named(offer: Offer) -> NumberedOffer:
    return NumberedOffer(offer.id, offer.display_no)


def _sweep(sessions: StoreSessions) -> ChromeSweep | None:
    return sweep_digest_chrome(sessions, clock=lambda: AT)


class Stored:
    """Real Offers, two fully chrome digest snippets, and the cases the sweep must spare."""

    def __init__(self, offers: StoreOffers) -> None:
        self.real_thin = _add(offers, _raw("101", "Architecte A", "Adventure Works"))
        self.chrome_a = _add(offers, _raw("102", BROADEN, RECOMMENDED))
        self.real_described = _add(offers, _raw("103", "Architecte C", "Litware"), described=True)
        self.chrome_b = _add(
            offers, _raw("104", "ELARGISSEZ VOTRE RECHERCHE", "Recommended for you")
        )
        self.partial = _add(offers, _raw("105", "Architecte D", RECOMMENDED))
        self.pasted_chrome = _add(
            offers, _raw("106", "Jobs for you", "Recommended for you"), described=True
        )

    @property
    def chrome(self) -> set[UUID]:
        return {self.chrome_a.id, self.chrome_b.id}

    @property
    def visible(self) -> set[UUID]:
        return {
            self.real_thin.id,
            self.real_described.id,
            self.partial.id,
            self.pasted_chrome.id,
        }


@pytest.fixture
def stored(offers: StoreOffers) -> Stored:
    return Stored(offers)


def _markers(migrated: Engine) -> list[HiddenOfferRow]:
    with Session(migrated) as session:
        return list(session.scalars(select(HiddenOfferRow).order_by(HiddenOfferRow.id)))


def _sweep_key(migrated: Engine) -> SettingRow | None:
    with Session(migrated) as session:
        return session.get(SettingRow, CHROME_SWEEP_KEY)


def test_the_sweep_hides_only_fully_chrome_digest_snippets_and_names_the_suspects(
    migrated: Engine, sessions: StoreSessions, offers: StoreOffers, stored: Stored
) -> None:
    done = _sweep(sessions)

    assert done == ChromeSweep(
        hidden=(_named(stored.chrome_a), _named(stored.chrome_b)),
        suspects=(_named(stored.partial), _named(stored.pasted_chrome)),
    )
    markers = _markers(migrated)
    assert {UUID(row.offer_id) for row in markers} == stored.chrome
    assert {(row.action, row.reason) for row in markers} == {("hidden", "digest_chrome")}
    assert {row.recorded_at for row in markers} == {"2026-10-05T03:00:00.000Z"}
    found = offers.get(stored.chrome_a.id)
    assert found == stored.chrome_a.model_copy(update={"is_hidden": True})  # never deleted
    assert offers.get_by_display_no(stored.chrome_a.display_no) == found


def test_the_sweep_runs_once_and_never_again(
    migrated: Engine,
    sessions: StoreSessions,
    offers: StoreOffers,
    stored: Stored,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    taken = _immediates(sessions, monkeypatch)
    _sweep(sessions)
    assert taken == [False, True]  # read without the lock, then hide under it
    key = _sweep_key(migrated)
    assert key is not None and key.value == '{"hidden": 2, "suspects": 2}'
    _add(offers, _raw("107", BROADEN, RECOMMENDED))  # e.g. stored by an older build

    assert _sweep(sessions) is None
    assert len(_markers(migrated)) == 2


def _immediates(sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record whether each unit of work the sweep opens takes the write lock."""
    taken: list[bool] = []
    real = sessions.unit_of_work

    def recording(*, immediate: bool = False) -> object:
        taken.append(immediate)
        return real(immediate=immediate)

    monkeypatch.setattr(sessions, "unit_of_work", recording)
    return taken


def test_a_sweep_with_nothing_to_hide_records_it_ran_without_the_write_lock(
    migrated: Engine,
    sessions: StoreSessions,
    offers: StoreOffers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _add(offers, _raw("201", "Architecte A", "Adventure Works"))
    taken = _immediates(sessions, monkeypatch)

    assert _sweep(sessions) == ChromeSweep(hidden=(), suspects=())
    assert taken == [False, False]
    assert _markers(migrated) == []
    assert _sweep_key(migrated) is not None
    assert _sweep(sessions) is None


def test_an_offer_with_work_done_is_a_suspect_never_hidden(
    migrated: Engine, sessions: StoreSessions, offers: StoreOffers
) -> None:
    manual = _add(offers, _raw("https://jobs.example.test/1", BROADEN, RECOMMENDED, MANUAL_SOURCE))
    with Session(migrated) as session, session.begin():
        session.execute(
            text(
                "INSERT INTO applications (id, offer_id, status) "
                "VALUES ('app-1', :offer_id, 'identified')"
            ),
            {"offer_id": str(_add(offers, _raw("301", "Jobs for you", RECOMMENDED)).id)},
        )

    done = _sweep(sessions)

    assert done is not None and done.hidden == ()
    assert len(done.suspects) == 2
    assert manual.id in {item.offer_id for item in done.suspects}


def test_a_hidden_offer_still_deduplicates(
    sessions: StoreSessions, offers: StoreOffers, stored: Stored
) -> None:
    _sweep(sessions)

    again = offers.add(
        _raw("102", BROADEN, RECOMMENDED), hydration="snippet_only", description=None
    )

    assert (again.created, again.offer.id, again.offer.is_hidden) == (
        False,
        stored.chrome_a.id,
        True,
    )


def test_unhiding_shows_the_offer_again_and_the_latest_marker_wins(
    migrated: Engine,
    sessions: StoreSessions,
    offers: StoreOffers,
    hidden: StoreHiddenOffers,
    stored: Stored,
) -> None:
    _sweep(sessions)
    assert {offer.id for offer in hidden.hidden()} == stored.chrome
    assert hidden.chrome_hidden_count() == 2

    assert hidden.unhide(stored.chrome_a.id) is True
    assert hidden.unhide(stored.chrome_a.id) is False  # already visible: nothing written
    assert hidden.unhide(stored.real_thin.id) is False

    assert [offer.id for offer in hidden.hidden()] == [stored.chrome_b.id]
    assert hidden.chrome_hidden_count() == 1
    assert stored.chrome_a.id in {offer.id for offer in offers.list()}
    found = offers.get(stored.chrome_a.id)
    assert found is not None and found.is_hidden is False
    assert [row.action for row in _markers(migrated)] == ["hidden", "hidden", "unhidden"]


def test_the_offer_list_leaves_hidden_offers_out(
    sessions: StoreSessions, offers: StoreOffers, stored: Stored
) -> None:
    assert {offer.id for offer in offers.list()} == stored.visible | stored.chrome

    _sweep(sessions)

    assert {offer.id for offer in offers.list()} == stored.visible
    assert not any(offer.is_hidden for offer in offers.list())


@pytest.mark.parametrize("include_all", [False, True])
def test_the_morning_queue_leaves_hidden_offers_out(
    include_all: bool, sessions: StoreSessions, offers: StoreOffers, stored: Stored
) -> None:
    scoring = OfferScoring(
        offers,
        StoreScores(sessions),
        StoreCriteria(sessions),
        lambda offer, force=False: pytest.fail("no Offer is scored"),  # type: ignore[arg-type,return-value]
        threshold=50,
    )
    _sweep(sessions)

    listed, _ = scoring.queue(include_all=include_all)

    assert {UUID(str(dto.id)) for dto in listed} == stored.visible


def test_the_scoring_sweep_leaves_hidden_offers_out(
    sessions: StoreSessions, offers: StoreOffers
) -> None:
    chrome = _add(offers, _raw("401", BROADEN, RECOMMENDED))
    real = _add(offers, _raw("402", "Architecte C", "Litware"), described=True)
    scores = StoreScores(sessions)
    sessions_sweep = _sweep(sessions)
    assert sessions_sweep is not None and sessions_sweep.hidden == (_named(chrome),)

    assert scores.stale_or_unscored() == [real.id]


def test_resolution_leaves_hidden_offers_out(sessions: StoreSessions, stored: Stored) -> None:
    resolutions = StoreResolutions(sessions)
    retry_before = "2026-10-05T00:00:00.000Z"
    assert stored.chrome_a.id in resolutions.due(50, retry_before, lambda company: True)

    _sweep(sessions)

    due = set(resolutions.due(50, retry_before, lambda company: True))
    assert due.isdisjoint(stored.chrome)
    assert stored.real_thin.id in due


def test_the_board_probe_leaves_hidden_offers_out(
    sessions: StoreSessions, offers: StoreOffers
) -> None:
    real = _add(offers, _raw("501", "Architecte A", "Adventure Works"))
    chrome = _add(offers, _raw("502", BROADEN, RECOMMENDED))
    prober = RegistryProber(
        EmployerRegistry(),
        offers,
        MemoryEmployerRegistry(),
        ScriptedFetcher(FakeRun()),
        probe_board,
        ProbeLimits(
            max_companies=15,
            max_slugs=2,
            requests_per_host=40,
            denylist=Denylist(DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT),
        ),
        threshold=50,
        scores=StoreScores(sessions),
        application=lambda offer_id: None,
        secret=lambda: SECRET,
        now=lambda: AT + timedelta(days=1),
    )
    before = {offer.id for company, _ in prober.due() for offer in company.offers}
    assert {real.id, chrome.id} <= before

    _sweep(sessions)

    after = {offer.id for company, _ in prober.due() for offer in company.offers}
    assert after == {real.id}


def test_the_eval_export_leaves_hidden_offers_out(sessions: StoreSessions, stored: Stored) -> None:
    _sweep(sessions)

    candidates = read_candidates(sessions, include_proposals=False)

    assert {item.offer_id for item in candidates} == stored.visible


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE hidden_offers SET action = 'unhidden'", HIDDEN_OFFERS_UPDATE_REJECTED),
        ("DELETE FROM hidden_offers", HIDDEN_OFFERS_DELETE_REJECTED),
    ],
)
def test_a_marker_can_be_neither_changed_nor_deleted(
    statement: str, message: str, migrated: Engine, sessions: StoreSessions, stored: Stored
) -> None:
    _sweep(sessions)

    with pytest.raises(HiddenOffersAppendOnlyViolation, match=message), migrated.begin() as c:
        c.execute(text(statement))

    assert len(_markers(migrated)) == 2


def test_a_marker_id_is_written_once(
    migrated: Engine, sessions: StoreSessions, stored: Stored
) -> None:
    _sweep(sessions)
    [first, _] = _markers(migrated)
    values = {
        "id": first.id,
        "offer_id": str(stored.real_thin.id),
        "action": "hidden",
        "reason": "digest_chrome",
    }

    with (
        pytest.raises(HiddenOffersAppendOnlyViolation, match=HIDDEN_OFFERS_REPLACE_REJECTED),
        migrated.begin() as connection,
    ):
        connection.execute(text(MARKER), values)


@pytest.mark.parametrize(
    ("action", "reason"),
    [("hidden", "too_short"), ("archived", "digest_chrome"), ("HIDDEN", "digest_chrome")],
)
def test_the_action_and_the_reason_are_checked(
    action: str, reason: str, migrated: Engine, stored: Stored
) -> None:
    values = {
        "id": "a-marker",
        "offer_id": str(stored.real_thin.id),
        "action": action,
        "reason": reason,
    }

    with pytest.raises(IntegrityError, match="CHECK constraint failed"), migrated.begin() as c:
        c.execute(text(MARKER), values)


def test_the_orm_row_mirrors_the_checks() -> None:
    checks = {
        str(constraint.sqltext)  # type: ignore[attr-defined]
        for constraint in HiddenOfferRow.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    }

    assert checks == {"action IN ('hidden', 'unhidden')", "reason IN ('digest_chrome')"}


def test_the_downgrade_refuses_while_a_marker_is_stored(
    migrated: Engine, sessions: StoreSessions, stored: Stored
) -> None:
    _sweep(sessions)

    with pytest.raises(RuntimeError, match="hidden_offers holds rows"), migrated.begin() as c:
        command.downgrade(migration_config(c), "0032")

    assert "hidden_offers" in inspect(migrated).get_table_names()


def test_the_downgrade_drops_an_empty_table_and_the_upgrade_restores_it(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0032")
    assert "hidden_offers" not in inspect(migrated).get_table_names()

    assert run_migrations(migrated) == ("0032", "0037")
    assert "hidden_offers" in inspect(migrated).get_table_names()
