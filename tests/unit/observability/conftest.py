"""Every observability test starts and ends with no sink and the system clock."""

from collections.abc import Iterator

import pytest

from propulse import observability


@pytest.fixture(autouse=True)
def _unconfigured() -> Iterator[None]:
    observability.configure(None, clock=observability.system_clock)
    yield
    observability.configure(None, clock=observability.system_clock)
