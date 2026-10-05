"""Form driving: each driver operation the container asks for, with its one audit entry (AD-30).

:class:`FormDriving` calls the :class:`~propulse.ports.form_driver.FormDriverPort` and emits
exactly one entry per operation, whatever its outcome (``ok``, refused, busy, unavailable or
failed): ``form_driver.read`` or ``form_driver.filled``, tagged ``form_driver``, whose ``status``
is the :class:`~propulse.domain.driver.DriverStatus`. The companion writes nothing to disk and
the store has one owner (AD-13, AD-29), so the audit is written here, never by the companion.

An entry names the host, the controls touched (typed, selected, uploaded or checked) by label
and reference, an upload by its file name only, the declined ones with their reasons, how many
submit-like controls were left untouched, and whether a list was cut at its cap. A label is cut
to fit the payload, never its reference; ``detail`` (the audit row only) keeps every entry whole.
A checked radio or checkbox is recorded exactly like a typed field. When the page itself acted
during a fill (``page_acted``), the entry lists what it did, by kind, method and host, and
carries the notice that the page may have sent the form, so Bruno checks the employer's site
before marking anything. A refusal or a wall (story 6.2) names the job board it was refused as
(``refused_as``) and the closed wall markers of what the driver saw, never page text. No value
is ever recorded, not even hashed: the plan's values never
reach an entry or stdout (AD-18).
"""

from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.driver import (
    DeclinedControl,
    DriverStatus,
    FilledControl,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    PageAction,
    WallMarker,
    request_host,
)
from propulse.domain.hashing import short_hash
from propulse.ports.form_driver import FormDriverPort

READ_EVENT: Final = "form_driver.read"
FILLED_EVENT: Final = "form_driver.filled"
MAX_PAYLOAD_TEXT: Final = 200
_LEVELS: Final[Mapping[DriverStatus, observability.Level]] = {
    DriverStatus.OK: "info",
    DriverStatus.HOST_REFUSED: "warning",
    DriverStatus.DRIVER_BUSY: "warning",
    DriverStatus.WINDOW_CLOSED: "warning",
    DriverStatus.FORM_IN_FRAME: "warning",
    DriverStatus.NO_FORM: "warning",
    DriverStatus.PAGE_ACTED: "error",
    DriverStatus.JOB_BOARD_REFUSED: "warning",
    DriverStatus.CAPTCHA: "warning",
    DriverStatus.LOGIN_REQUIRED: "warning",
    DriverStatus.ACCOUNT_REQUIRED: "warning",
    DriverStatus.DRIVER_UNAVAILABLE: "error",
    DriverStatus.NAVIGATION_FAILED: "error",
    DriverStatus.FAILED: "error",
    DriverStatus.DEADLINE: "error",
}


def _short(text: str) -> str:
    return text[:MAX_PAYLOAD_TEXT]


def _entry(label: str, reference: str, suffix: str = "") -> str:
    """``label [reference]suffix`` within the payload limit: the label is cut, not the reference.

    A reference too long to fit is named by its short hash; ``detail`` keeps it whole.
    """
    tail = f" [{reference}]{suffix}"
    if len(tail) > MAX_PAYLOAD_TEXT // 2:
        tail = f" [#{short_hash(reference)}]{suffix[: MAX_PAYLOAD_TEXT // 4]}"
    return label[: MAX_PAYLOAD_TEXT - len(tail)] + tail


def _file_suffix(control: FilledControl) -> str:
    return "" if control.file_name is None else f" (file: {control.file_name})"


def _touched(controls: Sequence[FilledControl]) -> tuple[str, ...]:
    return tuple(_entry(c.label, c.reference, _file_suffix(c)) for c in controls)


def _declined(controls: Sequence[DeclinedControl]) -> tuple[str, ...]:
    return tuple(_entry(c.label, c.reference, f": {c.reason.value}") for c in controls)


def _actions(actions: Sequence[PageAction]) -> tuple[str, ...]:
    return tuple(
        _short(" ".join(part for part in (a.kind.value, a.method, a.host) if part)) for a in actions
    )


def _fill_detail(result: FillResult) -> dict[str, object]:
    """Every touched and declined control whole, for the audit row only (never stdout)."""
    return {
        "touched": [c.model_dump(mode="json", exclude_none=True) for c in result.filled],
        "declined": [c.model_dump(mode="json") for c in result.declined],
        "page_actions": [a.model_dump(mode="json") for a in result.page_actions],
    }


def _level(status: DriverStatus) -> observability.Level:
    return _LEVELS.get(status, "error")


def _markers(markers: Sequence[WallMarker]) -> tuple[str, ...]:
    return tuple(marker.value for marker in markers)


class FormDriving:
    """Asks the form driver to read or fill a form, and audits each operation once."""

    def __init__(self, driver: FormDriverPort) -> None:
        """Wire the service.

        Args:
            driver: The form driver: the companion, through its loopback client.
        """
        self._driver = driver

    def read_form(self, request: FormRequest, *, offer_id: UUID | None = None) -> ObservedForm:
        """Read the form at ``request.url`` and audit the read.

        Args:
            request: The form's URL.
            offer_id: The Offer the form belongs to, when there is one.

        Returns:
            The observed form, or the named status that stopped the read.
        """
        try:
            form = self._driver.read_form(request)
        except Exception as err:  # the port never raises; if it does, it is audited as failed
            self._emit(READ_EVENT, request.url, DriverStatus.FAILED, offer_id, error=err)
            return ObservedForm(host=request_host(request.url), status=DriverStatus.FAILED)
        observability.emit(
            READ_EVENT,
            component=Component.FORM_DRIVER,
            level=_level(form.status),
            actor="bruno",
            offer_id=offer_id,
            status=form.status.value,
            payload={
                "host": _short(form.host),
                "controls": len(form.controls),
                "controls_truncated": form.controls_truncated,
                "submit_controls_untouched": len(form.submit_controls),
                "submit_controls_truncated": form.submit_controls_truncated,
                "refused_as": form.refused_as,
                "wall_markers": _markers(form.wall_markers),
            },
        )
        return form

    def fill_form(self, plan: FillPlan, *, offer_id: UUID | None = None) -> FillResult:
        """Fill the form at ``plan.url`` and audit the fill: never a value.

        Args:
            plan: The form's URL and each control's value, by reference.
            offer_id: The Offer the form belongs to, when there is one.

        Returns:
            What was set and declined, and the submit-like controls left untouched.
        """
        try:
            result = self._driver.fill_form(plan)
        except Exception as err:  # the port never raises; if it does, it is audited as failed
            self._emit(FILLED_EVENT, plan.url, DriverStatus.FAILED, offer_id, error=err)
            return FillResult(host=request_host(plan.url), status=DriverStatus.FAILED)
        observability.emit(
            FILLED_EVENT,
            component=Component.FORM_DRIVER,
            level=_level(result.status),
            actor="bruno",
            offer_id=offer_id,
            status=result.status.value,
            payload={
                "host": _short(result.host),
                "touched": _touched(result.filled),
                "declined": _declined(result.declined),
                "submit_controls_untouched": len(result.submit_controls),
                "submit_controls_truncated": result.submit_controls_truncated,
                "page_actions": _actions(result.page_actions),
                "notice": result.notice,
                "refused_as": result.refused_as,
                "wall_markers": _markers(result.wall_markers),
            },
            detail=_fill_detail(result),
        )
        return result

    def _emit(
        self,
        event: str,
        url: str,
        status: DriverStatus,
        offer_id: UUID | None,
        *,
        error: Exception,
    ) -> None:
        observability.emit(
            event,
            component=Component.FORM_DRIVER,
            level="error",
            actor="bruno",
            offer_id=offer_id,
            status=status.value,
            payload={"host": _short(request_host(url)), **observability.describe_error(error)},
        )
