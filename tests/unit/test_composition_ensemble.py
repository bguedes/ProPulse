"""Story 4.3b: whether generation runs the Ensemble, and the warning when it cannot."""

from collections.abc import Iterator

import pytest

from propulse import observability
from propulse.composition import UNWIRED_EVENT, UNWIRED_REASON, ensemble_on
from propulse.config.settings import Settings
from propulse.domain.llm import LlmRole
from tests.fixtures.cv.fakes import RecordingSink

BUDGETS = {LlmRole.JUDGE: 60.0}


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def test_the_switch_set_without_budgets_is_off_and_says_why(sink: RecordingSink) -> None:
    assert ensemble_on(Settings(ensemble=True), None) is False

    [entry] = sink.by_event(UNWIRED_EVENT)
    assert entry.level == "warning" and entry.component.value == "ensemble"
    assert entry.payload == {"reason": UNWIRED_REASON}


def test_the_switch_set_with_budgets_is_on(sink: RecordingSink) -> None:
    assert ensemble_on(Settings(ensemble=True), BUDGETS) is True
    assert sink.entries == []


@pytest.mark.parametrize("budgets", [None, BUDGETS])
def test_the_switch_unset_is_off_silently(
    sink: RecordingSink, budgets: dict[LlmRole, float] | None
) -> None:
    assert ensemble_on(Settings(), budgets) is False
    assert sink.entries == []


def test_the_switch_is_read_from_its_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_ENSEMBLE", "1")
    assert Settings().ensemble is True
    monkeypatch.setenv("PROPULSE_ENSEMBLE", "")
    assert Settings().ensemble is False
