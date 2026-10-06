"""Story 9.4's job columns (migration 0038): who started a job, how, and for which text."""

from collections.abc import Callable

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreJobs, StoreSessions, run_migrations
from propulse.adapters.store.migrate import migration_config
from propulse.domain.jobs import JobSummary, NewJobEvent
from propulse.domain.offers import Offer
from propulse.ports.errors import StoreError
from tests.integration.store.test_jobs_store import Ticking, _offer

DONE = NewJobEvent(stage="answers", status="ok", annotation="Answers drafted for Offer #1")
REFUSED = NewJobEvent(stage="adapt", status="degraded", annotation="CV adaptation degraded")


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def jobs(sessions: StoreSessions) -> StoreJobs:
    return StoreJobs(sessions, clock=Ticking())


def test_an_automatic_job_is_stored_as_the_system_s_with_its_text_hash(
    jobs: StoreJobs, sessions: StoreSessions
) -> None:
    target = _offer(sessions)

    job, created = jobs.start(
        target.id, 1, force=False, actor="system", trigger="auto", text_hash="a" * 16
    )

    assert created
    assert (job.actor, job.trigger, job.text_hash, job.automatic) == (
        "system",
        "auto",
        "a" * 16,
        True,
    )
    assert jobs.get(job.id) == job


def test_a_job_started_by_a_click_keeps_the_defaults(
    jobs: StoreJobs, sessions: StoreSessions
) -> None:
    job, _ = jobs.start(_offer(sessions).id, 1, force=False)

    assert (job.actor, job.trigger, job.text_hash) == ("bruno", "manual", None)


def test_an_automatic_job_must_be_the_system_s(
    jobs: StoreJobs, sessions: StoreSessions, migrated: Engine
) -> None:
    job, _ = jobs.start(_offer(sessions).id, 1, force=False)

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("UPDATE generation_jobs SET \"trigger\" = 'auto' WHERE id = :id"),
            {"id": str(job.id)},
        )
    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("UPDATE generation_jobs SET actor = 'robot' WHERE id = :id"),
            {"id": str(job.id)},
        )


def test_the_latest_job_and_every_job_of_each_offer_are_read_at_once(
    jobs: StoreJobs, sessions: StoreSessions
) -> None:
    first, second, idle = _offer(sessions, 1), _offer(sessions, 2), _offer(sessions, 3)
    old, _ = jobs.start(first.id, 1, force=False, text_hash="1" * 16)
    jobs.finish(old.id, DONE, result="ok", reason=None, summary=JobSummary())
    new, _ = jobs.start(first.id, 1, force=False, actor="system", trigger="auto")
    other, _ = jobs.start(second.id, 2, force=False, text_hash="2" * 16)

    latest = jobs.latest_for_offers([first.id, second.id, idle.id])
    every = jobs.jobs_for_offers([first.id, second.id, idle.id])

    assert {key: job.id for key, job in latest.items()} == {first.id: new.id, second.id: other.id}
    assert {key: [job.id for job in found] for key, found in every.items()} == {
        first.id: [old.id, new.id],
        second.id: [other.id],
    }


def test_joining_an_automatic_job_is_written_once_with_its_event(
    jobs: StoreJobs, sessions: StoreSessions, migrated: Engine
) -> None:
    job, _ = jobs.start(_offer(sessions).id, 1, force=False, actor="system", trigger="auto")
    joined_event = NewJobEvent(stage="adapt", status="running", annotation="Joined")

    joined = jobs.join(job.id, joined_event)
    again = jobs.join(job.id, joined_event)

    assert joined.joined_at is not None and again.joined_at == joined.joined_at
    assert (joined.owner, joined.automatic, joined.actor) == ("bruno", False, "system")
    assert [event.annotation for event in jobs.events_after(job.id, 0)] == ["Joined", "Joined"]
    jobs.finish(job.id, REFUSED, result="degraded", reason="cap", summary=JobSummary())
    assert jobs.automatic_finished_since("2026-01-01T00:00:00.000Z") == ()  # now the user's
    jobs_done, _ = jobs.start(_offer(sessions, 2).id, 2, force=False)
    jobs.finish(jobs_done.id, DONE, result="ok", reason=None, summary=JobSummary())
    with pytest.raises(StoreError):
        jobs.join(jobs_done.id, joined_event)  # a finished job is closed


def test_this_month_s_finished_automatic_jobs_are_listed(
    jobs: StoreJobs, sessions: StoreSessions
) -> None:
    target: Offer = _offer(sessions)
    mine, _ = jobs.start(target.id, 1, force=False)
    jobs.finish(mine.id, REFUSED, result="degraded", reason="cap", summary=JobSummary())
    auto, _ = jobs.start(target.id, 1, force=False, actor="system", trigger="auto")
    stored = jobs.finish(auto.id, REFUSED, result="degraded", reason="cap", summary=JobSummary())

    assert [job.id for job in jobs.automatic_finished_since("2026-09-01T00:00:00.000Z")] == [
        auto.id
    ]
    assert jobs.automatic_finished_since(stored.at[:4] + "-12-31T00:00:00.000Z") == ()


def test_the_0038_downgrade_refuses_while_an_automatic_job_is_stored(
    jobs: StoreJobs, sessions: StoreSessions, migrated: Engine
) -> None:
    jobs.start(_offer(sessions).id, 1, force=False, actor="system", trigger="auto")

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0037")

    columns = {column["name"] for column in inspect(migrated).get_columns("generation_jobs")}
    assert {"actor", "trigger", "text_hash", "joined_at"} <= columns


def test_the_0038_downgrade_drops_the_columns_of_clicked_jobs_only(
    jobs: StoreJobs, sessions: StoreSessions, migrated: Engine
) -> None:
    jobs.start(_offer(sessions).id, 1, force=False, text_hash="a" * 16)

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0037")

    columns = {column["name"] for column in inspect(migrated).get_columns("generation_jobs")}
    assert not {"actor", "trigger", "text_hash", "joined_at"} & columns
    assert run_migrations(migrated) == ("0037", "0038")
    [job] = jobs.unfinished()
    assert (job.actor, job.trigger, job.text_hash) == ("bruno", "manual", None)
