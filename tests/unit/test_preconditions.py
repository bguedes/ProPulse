"""The first-run gate: a fixed order, and a failure blocks every check after it."""

import pytest
from pydantic import ValidationError

from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)

KEYCHAIN, CV, INFERENCE = (
    Precondition.KEYCHAIN,
    Precondition.CV_LOCATION,
    Precondition.LOCAL_INFERENCE,
)


class Spy:
    """A check that records its calls and returns a fixed outcome."""

    def __init__(self, precondition: Precondition, outcome: CheckOutcome) -> None:
        self.precondition = precondition
        self.outcome = outcome
        self.calls = 0

    def __call__(self) -> CheckResult:
        self.calls += 1
        remedy = "fix it" if self.outcome is CheckOutcome.FAIL else None
        return CheckResult(
            precondition=self.precondition,
            outcome=self.outcome,
            resolved=f"{self.precondition.value}-value",
            remedy=remedy,
        )


def _spies(*outcomes: CheckOutcome) -> dict[Precondition, Spy]:
    return {item: Spy(item, outcome) for item, outcome in zip(ORDER, outcomes, strict=True)}


PASS, FAIL, BLOCKED = CheckOutcome.PASS, CheckOutcome.FAIL, CheckOutcome.BLOCKED


def test_the_order_is_keychain_inference_then_cv() -> None:
    assert ORDER == (KEYCHAIN, INFERENCE, CV)
    assert [item.value for item in ORDER] == ["keychain", "local_inference", "cv_location"]


def test_all_pass_is_green_and_runs_each_check_once() -> None:
    spies = _spies(PASS, PASS, PASS)

    report = evaluate(spies)

    assert report.green
    assert [result.precondition for result in report.results] == list(ORDER)
    assert [spy.calls for spy in spies.values()] == [1, 1, 1]
    assert all(result.remedy is None for result in report.results)


@pytest.mark.parametrize(
    ("outcomes", "expected", "calls"),
    [
        ((FAIL, PASS, PASS), [FAIL, BLOCKED, BLOCKED], [1, 0, 0]),
        ((PASS, FAIL, PASS), [PASS, FAIL, BLOCKED], [1, 1, 0]),
        ((PASS, PASS, FAIL), [PASS, PASS, FAIL], [1, 1, 1]),
    ],
    ids=["keychain", "local_inference", "cv_location"],
)
def test_a_failure_blocks_the_checks_after_it_without_running_them(
    outcomes: tuple[CheckOutcome, ...], expected: list[CheckOutcome], calls: list[int]
) -> None:
    spies = _spies(*outcomes)

    report = evaluate(spies)

    assert not report.green
    assert [result.outcome for result in report.results] == expected
    assert [spy.calls for spy in spies.values()] == calls


def test_a_blocked_result_names_the_failed_check_and_has_no_remedy() -> None:
    report = evaluate(_spies(PASS, FAIL, PASS))

    blocked = report.results[2]
    assert blocked.precondition is CV
    assert blocked.outcome is BLOCKED
    assert blocked.remedy is None
    assert "local_inference" in blocked.resolved
    assert report.results[1].remedy == "fix it"


def test_every_check_is_required() -> None:
    spies = _spies(PASS, PASS, PASS)
    del spies[CV]

    with pytest.raises(ValueError, match="cv_location"):
        evaluate(spies)


def test_a_check_must_report_its_own_precondition() -> None:
    spies: dict[Precondition, Spy] = _spies(PASS, PASS, PASS)
    spies[CV] = Spy(INFERENCE, PASS)

    with pytest.raises(ValueError, match="another precondition"):
        evaluate(spies)


def test_a_check_cannot_report_blocked() -> None:
    with pytest.raises(ValueError, match="pass or fail"):
        evaluate(_spies(BLOCKED, PASS, PASS))


def test_a_partial_report_is_never_green() -> None:
    [first] = evaluate(_spies(PASS, PASS, PASS)).results[:1]

    assert not GateReport(results=(first,)).green
    assert not GateReport(results=()).green


def test_results_are_frozen() -> None:
    result = evaluate(_spies(PASS, PASS, PASS)).results[0]

    with pytest.raises(ValidationError):
        result.outcome = FAIL  # type: ignore[misc]


def test_passed_names_each_check_that_passed_and_never_a_blocked_one() -> None:
    report = evaluate(_spies(PASS, FAIL, PASS))  # the CV check is blocked, never run

    assert report.passed(KEYCHAIN)
    assert not report.passed(INFERENCE)
    assert not report.passed(CV)
    assert not GateReport(results=()).passed(KEYCHAIN)
