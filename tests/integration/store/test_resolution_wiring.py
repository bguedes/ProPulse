"""Stories 8.3b, 8.4a and 8.5's production wiring: a scored offer resolved, its posting read,
and the careers health recorded and listed by the Watcher."""

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, text

from propulse.adapters.store import (
    StoreCareersHealth,
    StoreCriteria,
    StoreInputs,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.composition import wire_services
from propulse.config.careers import load_careers_config
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.config.watcher import load_watcher_config
from propulse.domain.careers import HealthObservation, HealthSource, HealthStatus
from propulse.domain.inputs import NewInputVersion
from propulse.domain.offers import RawOffer
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import REGISTRY, THALES_SITEMAP, FakeFetcher, thales_run
from tests.fixtures.scoring import CRITERIA, cv_version, output
from tests.unit.adapters.careers.readers import FakeRun, fixture

BUDGET_S = 30.0


def _attempts(engine: Engine) -> int:
    with engine.connect() as connection:
        counted = connection.execute(text("SELECT count(*) FROM resolution_attempts"))
        return int(counted.scalar_one())


def _read_statuses(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text("SELECT status FROM posting_reads")).scalars())


def test_wire_services_hands_a_scored_registry_offer_to_the_resolver(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    StoreCriteria(sessions).add(CRITERIA)
    StoreInputs(sessions).add_version(
        NewInputVersion(**cv_version().model_dump(exclude={"version", "imported_at"}))
    )
    fetcher = FakeFetcher(thales_run())
    services = wire_services(
        Settings(data_dir=tmp_path, score_threshold=70),
        sessions,
        FakeGateway(output(score=90)),
        load_model_config(),
        cv_budget_s=BUDGET_S,
        score_budget_s=BUDGET_S,
        adapt_budget_s=BUDGET_S,
        extract_budget_s=BUDGET_S,
        answer_budget_s=BUDGET_S,
        employers=REGISTRY,
        careers=load_careers_config(),
        careers_fetcher=fetcher,
    )
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="We build RAG platforms.",
    )
    offer = StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer
    resolver = services.resolver
    assert resolver is not None

    services.worker.enqueue(offer)
    assert services.worker.run_pending() == 1
    assert resolver.pending() == 1  # handed over by the Scorer's hook
    assert resolver.run_pending() == 1

    assert _attempts(engine) == 1
    assert _read_statuses(engine) == ["ok"]  # the top candidate's posting, read (8.4a)
    assert len(fetcher.keys) == 1
    stop = services.start_resolver()
    stop()  # the resolver starts and stops cleanly
    assert _attempts(engine) == 1
    assert _read_statuses(engine) == ["ok"]


def test_without_careers_settings_there_is_no_resolver(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = make_engine()
    run_migrations(engine)
    services = wire_services(
        Settings(data_dir=tmp_path),
        StoreSessions(engine),
        FakeGateway(),
        load_model_config(),
        cv_budget_s=BUDGET_S,
        score_budget_s=BUDGET_S,
        adapt_budget_s=BUDGET_S,
        extract_budget_s=BUDGET_S,
        answer_budget_s=BUDGET_S,
    )

    assert services.resolver is None
    services.start_resolver()()  # a no-op stop


def _health_rows(engine: Engine) -> list[tuple[str, str, str, str | None]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT employer, source, status, cause FROM careers_health ORDER BY id")
        )
        return [(row[0], row[1], row[2], row[3]) for row in rows]


def test_the_composed_app_records_a_degraded_site_and_its_watcher_lists_it(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    StoreCriteria(sessions).add(CRITERIA)
    StoreInputs(sessions).add_version(
        NewInputVersion(**cv_version().model_dump(exclude={"version", "imported_at"}))
    )
    changed = FakeRun(pages={THALES_SITEMAP: fixture("no_postings_sitemap.xml")})
    services = wire_services(
        Settings(data_dir=tmp_path, score_threshold=70),
        sessions,
        FakeGateway(output(score=90)),
        load_model_config(),
        cv_budget_s=BUDGET_S,
        score_budget_s=BUDGET_S,
        adapt_budget_s=BUDGET_S,
        extract_budget_s=BUDGET_S,
        answer_budget_s=BUDGET_S,
        watcher=load_watcher_config(),
        employers=REGISTRY,
        careers=load_careers_config(),
        careers_fetcher=FakeFetcher(changed),
    )
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="We build RAG platforms.",
    )
    offer = StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer
    resolver, discover = services.resolver, services.discover
    assert resolver is not None
    assert discover is not None
    # An employer no longer in the registry is never reported, however it was left.
    StoreCareersHealth(sessions).add(
        HealthObservation(
            "Atos", HealthSource.SITEMAP, HealthStatus.DEGRADED, "wrong_shape", "c" * 16
        )
    )

    services.worker.enqueue(offer)
    services.worker.run_pending()
    assert resolver.run_pending() == 1

    assert ("Thales", "sitemap", "degraded", "no_posting_urls") in _health_rows(engine)
    listed = discover.state().careers_degraded
    assert [(e.employer, e.source, e.cause) for e in listed] == [
        ("Thales", "sitemap", "no_posting_urls")
    ]
