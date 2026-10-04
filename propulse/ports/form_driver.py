"""The form driver's port (AD-30, ADR-0008): exactly ``read_form`` and ``fill_form``.

The driver runs on the host, in the companion; the container reaches it through this port and
its adapter, ``propulse.adapters.driver``, over the token-guarded loopback protocol (AD-29).
There is no submit operation, and no parameter beyond the request or the plan. An
implementation never raises into its caller: every failure is a
:class:`~propulse.domain.driver.DriverStatus` on the result.
"""

from typing import Protocol

from propulse.domain.driver import FillPlan, FillResult, FormRequest, ObservedForm


class FormDriverPort(Protocol):
    """Reads and fills an employer's form in a visible browser; it cannot submit one."""

    def read_form(self, request: FormRequest) -> ObservedForm:
        """Read the form at ``request.url``: its controls and its submit-like controls.

        Args:
            request: The form's URL.

        Returns:
            The observed form, or the named status that stopped the read.
        """
        ...

    def fill_form(self, plan: FillPlan) -> FillResult:
        """Fill the form at ``plan.url`` and hand the window to Bruno.

        Args:
            plan: The form's URL and each control's value, by reference.

        Returns:
            What was set and declined, and the submit-like controls left untouched.
        """
        ...
