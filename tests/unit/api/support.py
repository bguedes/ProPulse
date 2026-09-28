"""Shared gate reports for the API tests: every precondition green, or every one red."""

from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)


def report_green(green: bool) -> GateReport:
    """A report built directly: every precondition passes, or every one fails with a remedy."""
    return GateReport(
        results=tuple(
            CheckResult(
                precondition=item,
                outcome=CheckOutcome.PASS if green else CheckOutcome.FAIL,
                resolved="ok",
                remedy=None if green else "fix it",
            )
            for item in Precondition
        )
    )


def report_of(outcome: CheckOutcome) -> GateReport:
    """A report ``evaluate`` builds, every check in order returning ``outcome``."""
    checks = {
        item: (
            lambda item=item: CheckResult(
                precondition=item,
                outcome=outcome,
                resolved="value",
                remedy=None if outcome is CheckOutcome.PASS else "fix it",
            )
        )
        for item in ORDER
    }
    return evaluate(checks)
