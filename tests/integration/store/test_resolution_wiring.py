"""Stories 8.3b and 8.4a's production wiring: a scored offer is resolved, then its posting read."""

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, text

from propulse.adapters.store import (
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
from propulse.domain.inputs import NewInputVersion
from propulse.domain.offers import RawOffer
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import REGISTRY, FakeFetcher, thales_run
from tests.fixtures.scoring import CRITERIA, cv_version, output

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
