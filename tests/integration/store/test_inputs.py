"""The inputs store: append-only, monotonic CV versions and fingerprint-keyed flags."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, insert, update
from sqlalchemy.orm import Session

from propulse.adapters.store import InputVersionRow, StoreInputs, StoreSessions, run_migrations
from propulse.adapters.store.append_only import INPUTS_TRIGGER_MESSAGES
from propulse.adapters.store.migrate import migration_config
from propulse.domain.claims import ClaimKind, ClaimSet, derive_claims
from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.inputs import NewInputVersion
from propulse.domain.profile import derive_profile
from propulse.ports.errors import InputsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.cv.persona import faithful_document

MARKER = "Designed a retrieval platform serving 40 teams."


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def inputs(migrated: Engine) -> StoreInputs:
    return StoreInputs(
        StoreSessions(migrated), clock=lambda: datetime(2026, 9, 23, 8, 0, tzinfo=UTC)
    )


def _new(doc: CvDocument | None = None, source_hash: str = "aaaaaaaaaaaaaaaa") -> NewInputVersion:
    document = doc or faithful_document()
    return NewInputVersion(
        source_hash=source_hash,
        cv_document=document,
        claim_set=derive_claims(document),
        profile=derive_profile(document),
        voice_samples=("Short. Direct.",),
    )


def _edited() -> CvDocument:
    doc = faithful_document()
    first = doc.experience[0]
    edited = ExperienceEntry(
        **{**first.model_dump(), "bullets": (*first.bullets, "Mentored four engineers.")}
    )
    return doc.model_copy(update={"experience": (edited, *doc.experience[1:])})


def test_the_first_version_is_1_and_round_trips(inputs: StoreInputs) -> None:
    assert inputs.current() is None
    assert inputs.current_version() is None

    outcome = inputs.add_version(_new())

    assert outcome.created
    stored = outcome.version
    assert (stored.version, stored.imported_at) == (1, "2026-09-23T08:00:00.000Z")
    assert stored.cv_document == faithful_document()
    assert stored.voice_samples == ("Short. Direct.",)
    assert inputs.current() == stored
    assert inputs.get(1) == stored
    assert inputs.current_version() == 1


def test_a_new_version_leaves_the_earlier_one_unchanged(inputs: StoreInputs) -> None:
    first = inputs.add_version(_new()).version

    second = inputs.add_version(_new(_edited(), source_hash="bbbbbbbbbbbbbbbb")).version

    assert second.version == 2
    assert inputs.get(1) == first
    assert inputs.current() == second
    assert inputs.get(3) is None


def test_the_same_source_hash_adds_nothing(inputs: StoreInputs) -> None:
    inputs.add_version(_new())

    outcome = inputs.add_version(_new(_edited()))

    assert not outcome.created
    assert outcome.version.version == 1
    assert outcome.version.cv_document == faithful_document()
    assert inputs.current_version() == 1


def test_flags_are_keyed_by_fingerprint_and_carry_across_versions(inputs: StoreInputs) -> None:
    inputs.add_version(_new())
    fingerprint = derive_claims(faithful_document()).claims[0].fingerprint

    inputs.set_required(fingerprint, True)
    inputs.add_version(_new(_edited(), source_hash="bbbbbbbbbbbbbbbb"))

    current = inputs.current()
    assert current is not None
    assert fingerprint in current.claim_set.fingerprints()
    assert inputs.requirements() == {fingerprint: True}
    inputs.set_required(fingerprint, False)
    assert inputs.requirements() == {fingerprint: False}


@pytest.mark.parametrize("statement", ["update", "delete"])
def test_input_versions_are_append_only(
    inputs: StoreInputs, migrated: Engine, statement: str
) -> None:
    inputs.add_version(_new())
    change = (
        update(InputVersionRow).values(source_hash="cccccccccccccccc")
        if statement == "update"
        else delete(InputVersionRow)
    )

    with pytest.raises(InputsAppendOnlyViolation) as raised, Session(migrated) as session:
        session.execute(change)
        session.commit()

    assert isinstance(raised.value, StoreError)
    assert str(raised.value) in INPUTS_TRIGGER_MESSAGES
    assert MARKER not in str(raised.value)
    assert inputs.current_version() == 1
    assert inputs.get(1) is not None


def test_a_version_cannot_be_replaced(inputs: StoreInputs, migrated: Engine) -> None:
    stored = inputs.add_version(_new()).version
    row = {
        "id": "another",
        "version": 1,
        "imported_at": stored.imported_at,
        "source_hash": "dddddddddddddddd",
        "cv_document": "{}",
        "claim_set": "{}",
        "profile": "{}",
        "voice_samples": "[]",
    }

    with (
        pytest.raises(InputsAppendOnlyViolation),
        Session(migrated) as session,
    ):
        session.execute(insert(InputVersionRow).prefix_with("OR REPLACE").values(**row))
        session.commit()

    assert inputs.get(1) == stored


def test_the_cv_is_encrypted_at_rest(inputs: StoreInputs, migrated: Engine, db_path: Path) -> None:
    inputs.add_version(_new())
    migrated.dispose()

    for path in db_path.parent.iterdir():
        if path.is_file():
            content = path.read_bytes()
            assert MARKER.encode() not in content, path.name
            assert b"Example Corp" not in content, path.name


def _revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        from alembic.runtime.migration import MigrationContext

        return MigrationContext.configure(connection).get_current_revision()


def test_the_0004_downgrade_refuses_while_a_version_exists(
    inputs: StoreInputs, migrated: Engine
) -> None:
    stored = inputs.add_version(_new()).version

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0003")

    assert _revision(migrated) == "0024"
    assert inputs.get(1) == stored


def test_the_0004_downgrade_drops_empty_tables(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0003")

    assert _revision(migrated) == "0003"


@pytest.mark.parametrize("call", ["current", "current_version", "add_version", "requirements"])
def test_an_unmigrated_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    unmigrated = StoreInputs(StoreSessions(make_engine()))
    action = {
        "current": unmigrated.current,
        "current_version": unmigrated.current_version,
        "add_version": lambda: unmigrated.add_version(_new()),
        "requirements": unmigrated.requirements,
    }[call]

    with pytest.raises(StoreUnavailable):
        action()


def test_an_unreadable_row_is_a_store_error_without_content(
    inputs: StoreInputs, migrated: Engine
) -> None:
    secret = "Alex Example's unparseable CV"
    with Session(migrated) as session:
        session.execute(
            insert(InputVersionRow).values(
                id="broken",
                version=1,
                imported_at="2026-09-23T08:00:00.000Z",
                source_hash="eeeeeeeeeeeeeeee",
                cv_document='{"header": "' + secret + '"}',
                claim_set="{}",
                profile="{}",
                voice_samples="[]",
            )
        )
        session.commit()

    with pytest.raises(StoreError) as raised:
        inputs.current()

    assert type(raised.value) is StoreError
    assert secret not in str(raised.value)
    assert "Alex" not in str(raised.value)


def test_concurrent_first_flags_do_not_race(inputs: StoreInputs) -> None:
    fingerprint = "0123456789abcdef"
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def flag(value: bool) -> None:
        barrier.wait()
        try:
            inputs.set_required(fingerprint, value)
        except BaseException as err:  # collected and asserted below
            errors.append(err)

    threads = [threading.Thread(target=flag, args=(index % 2 == 0,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert set(inputs.requirements()) == {fingerprint}


def test_an_old_version_reads_back_with_the_new_claim_kinds(inputs: StoreInputs) -> None:
    """A version stored before story 3.4 held only bullets, technologies and certifications."""
    full = derive_claims(faithful_document())
    old_kinds = {ClaimKind.BULLET, ClaimKind.TECHNOLOGY, ClaimKind.CERTIFICATION}
    old = ClaimSet(claims=tuple(claim for claim in full.claims if claim.kind in old_kinds))
    inputs.add_version(_new().model_copy(update={"claim_set": old}))

    current = inputs.current()

    assert current is not None
    assert current.claim_set == full
    assert {claim.kind for claim in current.claim_set.claims} == set(ClaimKind)
    old_fingerprints = [claim.fingerprint for claim in old.claims]
    assert [claim.fingerprint for claim in current.claim_set.claims][: len(old.claims)] == (
        old_fingerprints
    )


def test_add_version_takes_the_write_lock_before_reading(migrated: Engine) -> None:
    sessions = StoreSessions(migrated)
    modes: list[bool] = []
    original = sessions.unit_of_work

    def recording(*, immediate: bool = False) -> object:
        modes.append(immediate)
        return original(immediate=immediate)

    sessions.unit_of_work = recording  # type: ignore[method-assign,assignment]
    inputs = StoreInputs(sessions, clock=lambda: datetime(2026, 9, 23, 8, 0, tzinfo=UTC))

    assert inputs.add_version(_new()).created
    assert modes == [True]
