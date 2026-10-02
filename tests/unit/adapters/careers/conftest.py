"""Fixtures for the careers fetcher's tests: the audit sink, the fake time and the site."""

from collections.abc import Iterator

import pytest

from propulse import observability
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.adapters.careers.support import FakeTime, Site


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def site(time: FakeTime) -> Site:
    return Site(time)
