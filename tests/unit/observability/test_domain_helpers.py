"""The domain helpers the emitter builds on: the component enum, short_hash and uuid7."""

import hashlib
import threading
import uuid

import pytest

from propulse.domain import ids
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash

AD18_COMPONENTS = {
    "watcher",
    "scorer",
    "hydrator",
    "field_anticipator",
    "cv_adapter",
    "ensemble",
    "judge",
    "package_assembler",
    "gateway",
    "api",
    "store",
    "launcher",
    "generator",  # story 3.7: the generation jobs' own entries
    "answer_drafter",  # story 3.8: the answers stage and the user's answer edits
    "careers",  # story 8.2: the careers fetcher's runs
    "form_driver",  # story 6.1: each form driver operation the container asks for
}
FIXED_MS = 1_790_000_000_123
MAX_48_BITS = (1 << 48) - 1


def _ms_of(value: uuid.UUID) -> int:
    return value.int >> 80


def test_component_holds_exactly_the_ad18_values() -> None:
    assert {member.value for member in Component} == AD18_COMPONENTS
    assert len(Component) == 16
    assert Component("store") is Component.STORE


def test_an_unknown_component_is_rejected() -> None:
    with pytest.raises(ValueError):
        Component("parser")


@pytest.mark.parametrize("data", ["", "Senior Data Architect at Acme", "é" * 50])
def test_short_hash_is_16_lowercase_hex_of_blake2s(data: str) -> None:
    digest = short_hash(data)

    assert digest == hashlib.blake2s(data.encode("utf-8")).hexdigest()[:16]
    assert len(digest) == 16
    assert digest == digest.lower()
    int(digest, 16)


def test_short_hash_treats_str_as_utf8_bytes() -> None:
    assert short_hash("offer text") == short_hash(b"offer text")
    assert short_hash("offer text") != short_hash("offer text ")


def test_uuid7_has_version_7_and_the_rfc_variant() -> None:
    value = ids.uuid7()

    assert value.version == 7
    assert value.variant == uuid.RFC_4122


@pytest.fixture
def fresh_sequence(monkeypatch: pytest.MonkeyPatch) -> ids._Sequence:
    """A sequence with no history, so an earlier id cannot push the timestamp forward."""
    sequence = ids._Sequence()
    monkeypatch.setattr(ids, "_SEQUENCE", sequence)
    return sequence


def test_uuid7_carries_the_given_millisecond(fresh_sequence: ids._Sequence) -> None:
    assert _ms_of(ids.uuid7(FIXED_MS)) == FIXED_MS


def test_uuid7_is_strictly_increasing_within_one_millisecond(
    fresh_sequence: ids._Sequence,
) -> None:
    made = [ids.uuid7(FIXED_MS + 10) for _ in range(2000)]

    assert {_ms_of(value) for value in made} == {FIXED_MS + 10}
    assert made == sorted(made)
    assert len(set(made)) == len(made)
    assert all(value.version == 7 for value in made)


def test_uuid7_stays_increasing_when_the_clock_steps_back(fresh_sequence: ids._Sequence) -> None:
    later = ids.uuid7(FIXED_MS + 1000)
    earlier_clock = ids.uuid7(FIXED_MS)

    assert earlier_clock > later


def test_uuid7_counter_overflow_advances_the_millisecond(fresh_sequence: ids._Sequence) -> None:
    first = ids.uuid7(FIXED_MS)
    fresh_sequence._last_random = (1 << 74) - 1

    after = ids.uuid7(FIXED_MS)

    assert _ms_of(first) == FIXED_MS
    assert _ms_of(after) == FIXED_MS + 1
    assert after > first


def test_uuid7_is_unique_across_threads() -> None:
    made: list[uuid.UUID] = []
    lock = threading.Lock()

    def worker() -> None:
        batch = [ids.uuid7() for _ in range(500)]
        with lock:
            made.extend(batch)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(set(made)) == 4000


def test_uuid7_counter_overflow_in_the_last_millisecond_is_refused(
    fresh_sequence: ids._Sequence,
) -> None:
    last = ids.uuid7(MAX_48_BITS)
    fresh_sequence._last_random = (1 << 74) - 1

    with pytest.raises(ValueError):
        ids.uuid7(MAX_48_BITS)

    assert _ms_of(last) == MAX_48_BITS


@pytest.mark.parametrize("bad", [-1, MAX_48_BITS + 1])
def test_uuid7_rejects_a_timestamp_outside_48_bits(bad: int) -> None:
    with pytest.raises(ValueError):
        ids.uuid7(bad)
