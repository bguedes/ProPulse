"""The first-run gate: three ordered preconditions, each passing, failing or blocked.

The checks themselves do I/O (the key, a file, an HTTP probe), so they are built by the
composition root and handed in as callables. This module only fixes their order and the rule
that a failure blocks every check after it: a blocked check is never run.
"""

from collections.abc import Callable, Mapping
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.llm import HostedRoute

NOT_CHECKED: Final = "not checked"


@unique
class Precondition(StrEnum):
    """The three preconditions, in the order they are checked.

    The local model comes before the CV location (story 2.8): the CV import calls the
    ``CV_IMPORTER`` model, so a missing CV must never hide whether the model answers.
    """

    KEYCHAIN = "keychain"
    LOCAL_INFERENCE = "local_inference"
    CV_LOCATION = "cv_location"


ORDER: Final = tuple(Precondition)


@unique
class CheckOutcome(StrEnum):
    """What a check found; ``blocked`` means an earlier check failed, so it did not run."""

    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"


class CheckResult(BaseModel):
    """One check's outcome.

    Attributes:
        precondition: The check.
        outcome: Pass, fail or blocked.
        resolved: The value the check used, such as the address it tried.
        remedy: What resolves a failure; ``None`` unless the outcome is ``fail``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    precondition: Precondition
    outcome: CheckOutcome
    resolved: str
    remedy: str | None = None


class GateReport(BaseModel):
    """The three results, in check order, and the roles that leave the machine.

    Attributes:
        results: One result per precondition, in ``ORDER``.
        hosted: Every route a role's input may take off the machine (ADR-0009); it is shown
            beside the checks and never changes :attr:`green`.
        trace_collector: The trace collector's host when tracing is on (story 4.8,
            ADR-0011), shown with the hosted routes; ``None`` when tracing is off.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    results: tuple[CheckResult, ...]
    hosted: tuple[HostedRoute, ...] = ()
    trace_collector: str | None = None

    @property
    def green(self) -> bool:
        """Whether every precondition passed."""
        return len(self.results) == len(ORDER) and all(
            result.outcome is CheckOutcome.PASS for result in self.results
        )

    def passed(self, precondition: Precondition) -> bool:
        """Whether ``precondition`` passed; a blocked or failed check did not."""
        return any(
            result.precondition is precondition and result.outcome is CheckOutcome.PASS
            for result in self.results
        )


type Check = Callable[[], CheckResult]


def blocked(precondition: Precondition, by: Precondition) -> CheckResult:
    """Build the result of a check that was not run because ``by`` failed.

    Args:
        precondition: The check that was skipped.
        by: The earlier check that failed.

    Returns:
        A ``blocked`` result with no remedy.
    """
    return CheckResult(
        precondition=precondition,
        outcome=CheckOutcome.BLOCKED,
        resolved=f"{NOT_CHECKED} until {by.value} passes",
    )


def evaluate(
    checks: Mapping[Precondition, Check],
    hosted: tuple[HostedRoute, ...] = (),
    trace_collector: str | None = None,
) -> GateReport:
    """Run the checks in the fixed order; after the first failure, the rest are blocked.

    Args:
        checks: One callable per precondition. A blocked check is never called.
        hosted: The roles that leave the machine, carried into the report unchanged.
        trace_collector: The trace collector's host, or ``None``; carried unchanged.

    Returns:
        The report, in ``ORDER``.

    Raises:
        ValueError: A precondition has no check, or a check reported another precondition
            or the ``blocked`` outcome.
    """
    missing = [item.value for item in ORDER if item not in checks]
    if missing:
        raise ValueError(f"no check for: {', '.join(missing)}")
    results: list[CheckResult] = []
    failed: Precondition | None = None
    for precondition in ORDER:
        if failed is not None:
            results.append(blocked(precondition, failed))
            continue
        result = checks[precondition]()
        if result.precondition is not precondition:
            raise ValueError(f"the {precondition.value} check reported another precondition")
        if result.outcome is CheckOutcome.BLOCKED:
            raise ValueError(f"the {precondition.value} check must pass or fail")
        if result.outcome is CheckOutcome.FAIL:
            failed = precondition
        results.append(result)
    return GateReport(results=tuple(results), hosted=hosted, trace_collector=trace_collector)
