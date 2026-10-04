"""The form driver's boundary objects: closed, frozen, and unable to ask for a submit."""

from enum import StrEnum

import pytest
from pydantic import BaseModel, ValidationError

from propulse.domain import driver
from propulse.domain.driver import (
    ControlKind,
    DriverStatus,
    FillEntry,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedControl,
    ObservedForm,
    SubmitControl,
    SubmitKind,
    request_host,
)


def _defined(kind: type) -> list[type]:
    return [
        value
        for value in vars(driver).values()
        if isinstance(value, type)
        and issubclass(value, kind)
        and value.__module__ == driver.__name__
        and not value.__name__.startswith("_")
    ]


MODELS = _defined(BaseModel)
ENUMS = _defined(StrEnum)
ALLOWED_SUBMIT_NAMES = {
    ("ObservedForm", "submit_controls"),
    ("ObservedForm", "submit_controls_truncated"),
    ("FillResult", "submit_controls"),
    ("FillResult", "submit_controls_truncated"),
}
"""The only fields naming submit: the lists of untouched :class:`SubmitControl` and their caps."""


def test_the_status_enum_is_closed() -> None:
    assert {status.value for status in DriverStatus} == {
        "ok",
        "host_refused",
        "driver_busy",
        "driver_unavailable",
        "navigation_failed",
        "window_closed",
        "failed",
        "deadline",
        "page_acted",
        "form_in_frame",
        "no_form",
    }


def test_no_field_name_or_enum_value_could_ask_for_a_submit() -> None:
    assert len(MODELS) >= 9 and len(ENUMS) >= 5  # the check is not vacuous
    fields = {
        (model.__name__, name)
        for model in MODELS
        for name in model.model_fields
        if "submit" in name.lower()
    }
    values = [member.value for enum in ENUMS for member in enum if "submit" in member.value]

    assert fields == ALLOWED_SUBMIT_NAMES
    assert values == []
    assert set(SubmitControl.model_fields) == {"label", "kind", "touched"}
    assert [model.__name__ for model in MODELS if "submit" in model.__name__.lower()] == [
        "SubmitControl"
    ]


def test_a_submit_control_is_always_untouched() -> None:
    control = SubmitControl(label="Apply", kind=SubmitKind.BUTTON)

    assert control.touched is False
    with pytest.raises(ValidationError):
        SubmitControl(label="Apply", kind=SubmitKind.BUTTON, touched=True)  # type: ignore[arg-type]


@pytest.mark.parametrize("model", MODELS)
def test_every_model_is_frozen_and_refuses_extra_fields(model: type[BaseModel]) -> None:
    assert model.model_config.get("frozen") is True
    assert model.model_config.get("extra") == "forbid"


def test_a_plan_refuses_a_submit_flag_and_is_frozen() -> None:
    with pytest.raises(ValidationError):
        FillPlan.model_validate({"url": "https://a.example/x", "submit": True})
    plan = FillPlan(url="https://a.example/x")
    with pytest.raises(ValidationError):
        plan.url = "https://b.example/"  # type: ignore[misc]


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://a.example/",
        "https://",
        "not a url",
        "https://user@host/",
    ],
)
def test_requests_and_plans_take_http_urls_with_a_host_only(url: str) -> None:
    with pytest.raises(ValidationError):
        FormRequest(url=url)
    with pytest.raises(ValidationError):
        FillPlan(url=url)


def test_a_url_is_stripped_and_its_host_named() -> None:
    request = FormRequest(url="  HTTPS://Boards.Greenhouse.io/acme/jobs/1 ")

    assert request.url == "HTTPS://Boards.Greenhouse.io/acme/jobs/1"
    assert request_host(request.url) == "boards.greenhouse.io"
    assert request_host("") == ""


def test_limits_are_enforced() -> None:
    with pytest.raises(ValidationError):
        FillEntry(reference="", label="A", kind=ControlKind.TEXT, value="x")
    with pytest.raises(ValidationError):
        FillEntry(
            reference="r",
            label="A",
            kind=ControlKind.TEXT,
            value="x" * (driver.MAX_VALUE_LENGTH + 1),
        )
    with pytest.raises(ValidationError):
        FillEntry.model_validate({"reference": "r", "value": "x"})  # the read's label and kind
    entry = FillEntry(reference="r", label="A", kind=ControlKind.TEXT, value="v")
    with pytest.raises(ValidationError):
        FillPlan(url="https://a.example/", entries=(entry,) * (driver.MAX_ENTRIES + 1))
    with pytest.raises(ValidationError):
        ObservedControl(reference="r", label="l", kind=ControlKind.TEXT, maxlength=-1)


def test_results_round_trip_through_json() -> None:
    form = ObservedForm(
        host="h",
        status=DriverStatus.OK,
        submit_controls=(SubmitControl(label="Apply", kind=SubmitKind.LINK),),
    )
    result = FillResult(host="h", status=DriverStatus.WINDOW_CLOSED)

    assert ObservedForm.model_validate_json(form.model_dump_json()) == form
    assert FillResult.model_validate_json(result.model_dump_json()) == result
