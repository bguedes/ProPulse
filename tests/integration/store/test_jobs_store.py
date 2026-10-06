"""The generation jobs store (story 3.7): one job in flight per Offer, append-only events."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    JobEventRow,
    StoreJobs,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ids import uuid7
from propulse.domain.jobs import JobStatus, JobSummary, NewJobEvent
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.ports.errors import JobEventsAppendOnlyViolation, StoreError, StoreUnavailable

CLOCK = datetime(2026, 9, 29, 8, 0, tzinfo=UTC)
RUNNING = NewJobEvent(stage="adapt", status="running", annotation="Adapting CV for Offer #1")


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
def jobs(sessions: StoreSessions) -> StoreJobs:
    return StoreJobs(sessions, clock=Ticking())


def _offer(sessions: StoreSessions, number: int = 1) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=f"https://example.com/{number}",
        title=f"Architect {number}",
        company=f"Corp {number}",
        listing_url=f"https://example.com/{number}",
        snippet="text",
    )
    offers = StoreOffers(sessions, clock=lambda: CLOCK)
    return offers.add(raw, hydration="pasted", description="text").offer


@pytest.fixture
def stored_offer(sessions: StoreSessions) -> Offer:
    return _offer(sessions)


def _event(annotation: str, status: str = "running") -> NewJobEvent:
    return NewJobEvent(stage="adapt", status=status, annotation=annotation)  # type: ignore[arg-type]


def test_a_job_is_created_queued_and_a_second_start_answers_it(
    jobs: StoreJobs, stored_offer: Offer
) -> None:
    job, created = jobs.start(stored_offer.id, stored_offer.display_no, force=True)
    again, created_again = jobs.start(stored_offer.id, stored_offer.display_no, force=False)

    assert created and not created_again
    assert again == job
    assert (job.status, job.force, job.resumed, job.result) == (JobStatus.QUEUED, True, False, None)
    assert job.display_no == stored_offer.display_no
    assert job.created_at.endswith("Z")
    assert jobs.get(job.id) == job


def test_a_finished_job_lets_a_new_one_start(jobs: StoreJobs, stored_offer: Offer) -> None:
    first, _ = jobs.start(stored_offer.id, 1, force=False)
    jobs.finish(first.id, _event("done", "ok"), result="ok", reason=None, summary=JobSummary())

    second, created = jobs.start(stored_offer.id, 1, force=False)

    assert created and second.id != first.id


def test_each_offer_has_its_own_job(jobs: StoreJobs, sessions: StoreSessions) -> None:
    one, two = _offer(sessions, 1), _offer(sessions, 2)

    first, _ = jobs.start(one.id, one.display_no, force=False)
    second, created = jobs.start(two.id, two.display_no, force=False)

    assert created and first.id != second.id


def test_the_database_holds_one_job_in_flight_per_offer(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    jobs.start(stored_offer.id, 1, force=False)

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO generation_jobs (id, offer_id, display_no, force, status, "
                "created_at) VALUES ('x', :offer, 1, 0, 'running', 't')"
            ),
            {"offer": str(stored_offer.id)},
        )


@pytest.mark.parametrize(
    "values",
    [
        "status = 'finished', result = 'ok'",  # finished without finished_at
        "finished_at = 't'",  # finished_at while in flight
    ],
)
def test_finished_at_is_set_exactly_when_the_job_is_finished(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine, values: str
) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(f"UPDATE generation_jobs SET {values} WHERE id = :id"), {"id": str(job.id)}
        )


def test_events_are_numbered_from_one_and_replayed_in_order(
    jobs: StoreJobs, stored_offer: Offer
) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)

    first = jobs.append(job.id, RUNNING, status=JobStatus.RUNNING)
    jobs.append(job.id, _event("Attempt 1 of 3"))
    jobs.append(job.id, _event("Attempt 1 of 3: tone check failed"))
    last = jobs.finish(
        job.id,
        _event("CV adapted for Offer #1", "ok"),
        result="ok",
        reason=None,
        summary=JobSummary(cache_hit=False, tone_flags=2, keyword_flags=1),
    )

    assert (first.seq, last.seq) == (1, 4)
    assert [event.seq for event in jobs.events_after(job.id, 2)] == [3, 4]
    assert jobs.events_after(job.id, 4) == ()
    snapshot = jobs.snapshot(job.id)
    assert snapshot is not None
    assert snapshot.events == jobs.events_after(job.id, 0)
    assert [event.annotation for event in snapshot.events][-1] == "CV adapted for Offer #1"
    finished = snapshot.job
    assert (finished.status, finished.result, finished.reason) == (JobStatus.FINISHED, "ok", None)
    assert finished.summary == JobSummary(tone_flags=2, keyword_flags=1)
    assert finished.finished_at == last.at


def test_append_sets_the_status_with_its_event(jobs: StoreJobs, stored_offer: Offer) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)

    jobs.append(job.id, RUNNING, status=JobStatus.RUNNING)

    stored = jobs.get(job.id)
    assert stored is not None and stored.status is JobStatus.RUNNING


def test_a_finished_job_takes_no_more_event(jobs: StoreJobs, stored_offer: Offer) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)
    jobs.finish(job.id, _event("x", "failed"), result="failed", reason="R", summary=JobSummary())

    with pytest.raises(StoreError):
        jobs.append(job.id, RUNNING)
    with pytest.raises(StoreError):
        jobs.requeue(job.id, RUNNING)
    with pytest.raises(StoreError):
        jobs.finish(job.id, _event("y", "ok"), result="ok", reason=None, summary=JobSummary())
    assert len(jobs.events_after(job.id, 0)) == 1


def test_an_unknown_job_is_none_and_takes_no_event(jobs: StoreJobs) -> None:
    unknown = uuid7()

    assert jobs.get(unknown) is None
    assert jobs.snapshot(unknown) is None
    assert jobs.events_after(unknown, 0) == ()
    with pytest.raises(StoreError):
        jobs.append(unknown, RUNNING)


def test_requeue_marks_the_job_resumed_and_unfinished_lists_oldest_first(
    jobs: StoreJobs, sessions: StoreSessions
) -> None:
    one, two, three = (_offer(sessions, number) for number in (1, 2, 3))
    first, _ = jobs.start(one.id, 1, force=True)
    second, _ = jobs.start(two.id, 2, force=False)
    done, _ = jobs.start(three.id, 3, force=False)
    jobs.append(first.id, RUNNING, status=JobStatus.RUNNING)
    jobs.finish(done.id, _event("x", "ok"), result="ok", reason=None, summary=JobSummary())

    assert [job.id for job in jobs.unfinished()] == [first.id, second.id]
    resumed = jobs.requeue(first.id, _event("Resumed after a restart"))

    stored = jobs.get(first.id)
    assert stored is not None
    assert (stored.status, stored.resumed, stored.force) == (JobStatus.QUEUED, True, True)
    assert resumed.seq == 2


@pytest.mark.parametrize(
    "statement",
    [
        update(JobEventRow).values(annotation="changed"),
        delete(JobEventRow),
        text("INSERT OR REPLACE INTO job_events SELECT * FROM job_events"),
    ],
)
def test_the_events_are_append_only(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine, statement: object
) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)
    jobs.append(job.id, RUNNING)

    with pytest.raises(JobEventsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


def test_the_0019_downgrade_refuses_while_a_job_is_stored(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    jobs.start(stored_offer.id, 1, force=False)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0018")

    assert "generation_jobs" in inspect(migrated).get_table_names()


def test_the_0019_downgrade_drops_both_empty_tables(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0018")

    names = inspect(migrated).get_table_names()
    assert "generation_jobs" not in names and "job_events" not in names
    assert run_migrations(migrated) == ("0018", "0038")


def test_the_latest_job_of_an_offer_is_its_newest_whatever_its_status(
    jobs: StoreJobs, sessions: StoreSessions, stored_offer: Offer
) -> None:
    other = _offer(sessions, 2)
    assert jobs.latest_for_offer(stored_offer.id) is None

    first, _ = jobs.start(stored_offer.id, 1, force=False)
    jobs.finish(first.id, _event("done", "ok"), result="ok", reason=None, summary=JobSummary())
    second, _ = jobs.start(stored_offer.id, 1, force=True)
    jobs.start(other.id, 2, force=False)

    latest = jobs.latest_for_offer(stored_offer.id)
    assert latest is not None
    assert (latest.id, latest.status) == (second.id, JobStatus.QUEUED)
    jobs.finish(
        second.id, _event("cap", "degraded"), result="degraded", reason="cap", summary=JobSummary()
    )
    finished = jobs.latest_for_offer(stored_offer.id)
    assert finished is not None
    assert (finished.id, finished.result, finished.reason) == (second.id, "degraded", "cap")


@pytest.mark.parametrize("call", ["start", "get", "unfinished", "latest_for_offer"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], stored_offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = make_engine(tmp_path / "fresh.db")  # never migrated: no tables
    store = StoreJobs(StoreSessions(fresh))
    with pytest.raises(StoreUnavailable):
        if call == "start":
            store.start(stored_offer.id, 1, force=False)
        elif call == "get":
            store.get(uuid7())
        elif call == "latest_for_offer":
            store.latest_for_offer(stored_offer.id)
        else:
            store.unfinished()


def test_an_unreadable_row_is_a_store_error(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO job_events (id, job_id, seq, stage, status, annotation, at) "
                "VALUES ('y', :job, 1, 'nope', 'running', 'x', 't')"
            ),
            {"job": str(job.id)},
        )

    with pytest.raises(StoreError, match="could not be read back"):
        jobs.events_after(job.id, 0)


# ------------------------------------------------------------------ story 9.2: the job's scope


def test_a_job_keeps_its_scope_and_one_is_in_flight_across_scopes(
    jobs: StoreJobs, stored_offer: Offer
) -> None:
    answers, created = jobs.start(stored_offer.id, 1, force=False, scope="answers")
    joined, again = jobs.start(stored_offer.id, 1, force=True, scope="full")

    assert created and not again
    assert joined.id == answers.id and joined.scope == "answers"
    stored = jobs.get(answers.id)
    assert stored is not None and stored.scope == "answers"
    jobs.finish(answers.id, _event("done", "ok"), result="ok", reason=None, summary=JobSummary())
    full, _ = jobs.start(stored_offer.id, 1, force=False)
    assert full.scope == "full"
    assert [job.scope for job in jobs.unfinished()] == ["full"]


def test_a_scope_outside_the_two_is_refused_by_the_table(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    job, _ = jobs.start(stored_offer.id, 1, force=False)

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("UPDATE generation_jobs SET scope = 'cv' WHERE id = :id"), {"id": str(job.id)}
        )


def test_the_0036_downgrade_refuses_while_an_answers_job_is_stored(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    jobs.start(stored_offer.id, 1, force=False, scope="answers")

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0035")

    columns = {column["name"] for column in inspect(migrated).get_columns("generation_jobs")}
    assert "scope" in columns


def test_the_0036_downgrade_drops_the_scope_of_full_jobs_only(
    jobs: StoreJobs, stored_offer: Offer, migrated: Engine
) -> None:
    jobs.start(stored_offer.id, 1, force=False)

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0035")

    columns = {column["name"] for column in inspect(migrated).get_columns("generation_jobs")}
    assert "scope" not in columns
    assert run_migrations(migrated) == ("0035", "0038")
    [job] = jobs.unfinished()
    assert job.scope == "full"
