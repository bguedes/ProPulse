"""Bruno's interface settings, behind the first-run gate (story 2.5).

- ``GET /api/settings/ui`` reads the stored interface preferences: ``data`` is ``{theme}``,
  ``daylight``, ``lamplight``, or ``null`` before Bruno ever picked one (the app then follows
  the OS colour scheme);
- ``PUT /api/settings/ui`` stores ``{theme}``, ``daylight`` or ``lamplight``, and answers it
  back. It requires the header ``X-ProPulse-Client: app`` and refuses a ``Sec-Fetch-Site`` other
  than ``same-origin`` (absent is accepted: not every client sends it), so another site cannot
  change a setting. A body that is not exactly ``{theme}`` with one of the two values is 422
  ``invalid_input``, and nothing is stored. A pick that changes the stored theme is recorded
  as ``settings.changed``, by Bruno; re-picking the stored theme records nothing.

- ``PUT /api/settings/ui/welcomed`` records that the first-run welcome line was shown (story
  2.8): it merges ``welcomed: true`` into the ``ui`` document, like a theme pick, with the same
  client-header and same-origin checks, and answers ``{welcomed: true}``. It takes no body. The
  flag is read by the gate report's ``first_run`` (:mod:`propulse.api.gate`), never here.

The preferences are the ``ui`` document of the injected :class:`SettingsRepository`; a pick is
merged into it in one store transaction, keeping keys this module does not know (a stored
document that is not a JSON object is replaced). Both routes declare their response models, so the
OpenAPI schema, and the frontend's generated types, are typed.
"""

from typing import Any, Final, Literal

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from propulse import observability
from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    APP_FORBIDDEN_MESSAGE,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    INVALID_INPUT,
    STORE_FAILED,
    STORE_UNAVAILABLE,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
from propulse.domain.components import Component
from propulse.ports.errors import StoreError
from propulse.ports.settings import SettingsRepository

UI_PATH: Final = "/api/settings/ui"
WELCOMED_PATH: Final = "/api/settings/ui/welcomed"
UI_KEY: Final = "ui"
THEME_FIELD: Final = "theme"
WELCOMED_FIELD: Final = "welcomed"
CHANGED_EVENT: Final = "settings.changed"
MAX_BODY_BYTES: Final = 1_000
CROSS_SITE_MESSAGE: Final = "settings are changed only from ProPulse's own page"
INVALID_MESSAGE: Final = 'the body must be exactly {"theme": "daylight" | "lamplight"}'

type Theme = Literal["daylight", "lamplight"]


class UiSettings(BaseModel):
    """The interface preferences; ``theme`` is ``None`` until Bruno picks one."""

    model_config = ConfigDict(frozen=True)

    theme: Theme | None


class ThemeChoice(BaseModel):
    """An explicit pick of the colour mode."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    theme: Theme


class Welcomed(BaseModel):
    """The welcome line was shown; the flag is only ever set, never cleared."""

    model_config = ConfigDict(frozen=True)

    welcomed: bool


class WelcomedEnvelope(Envelope[Welcomed]):
    """The envelope of ``PUT /api/settings/ui/welcomed``."""


class UiSettingsEnvelope(Envelope[UiSettings]):
    """The envelope of ``GET /api/settings/ui``."""


class ThemeChoiceEnvelope(Envelope[ThemeChoice]):
    """The envelope of ``PUT /api/settings/ui``: the stored pick."""


ERROR_RESPONSES: Final = error_responses(HTTP_FORBIDDEN, HTTP_INVALID, HTTP_ERROR)
PUT_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ThemeChoice"}}},
    }
}


def _respond(data: BaseModel) -> JSONResponse:
    return ok(data.model_dump(mode="json"))


def _store_failed() -> JSONResponse:
    return failure(STORE_UNAVAILABLE, STORE_FAILED, HTTP_ERROR)


def _stored(store: SettingsRepository) -> dict[str, JsonValue]:
    """The stored ``ui`` document, or an empty one.

    Raises:
        StoreError: The store could not be read, or the document is not a JSON object.
    """
    document = store.read(UI_KEY)
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise StoreError("the ui settings are not a JSON object")
    return document


def read_ui(store: SettingsRepository) -> UiSettings:
    """The interface preferences.

    Raises:
        StoreError: The store could not be read, or the stored theme is not valid.
    """
    try:
        return UiSettings.model_validate({THEME_FIELD: _stored(store).get(THEME_FIELD)})
    except ValidationError as err:
        raise StoreError("the stored theme is not valid") from err


def write_theme(store: SettingsRepository, choice: ThemeChoice) -> ThemeChoice:
    """Store ``choice`` in one transaction, keeping the other ``ui`` keys.

    ``settings.changed`` is recorded only when the stored theme actually changed.

    Raises:
        StoreError: The store could not be read or written; nothing was recorded.
    """
    previous, _ = store.update(UI_KEY, {THEME_FIELD: choice.theme})
    before = previous.get(THEME_FIELD) if isinstance(previous, dict) else None
    if before == choice.theme:
        return choice
    observability.emit(
        CHANGED_EVENT,
        component=Component.API,
        actor="bruno",
        status="updated",
        payload={"key": UI_KEY, THEME_FIELD: choice.theme},
    )
    return choice


def read_welcomed(store: SettingsRepository) -> bool:
    """Whether the first-run welcome line was shown: ``welcomed`` is exactly ``true``.

    Raises:
        StoreError: The store could not be read, or the document is not a JSON object.
    """
    return _stored(store).get(WELCOMED_FIELD) is True


def write_welcomed(store: SettingsRepository) -> Welcomed:
    """Merge ``welcomed: true`` into the ``ui`` document in one transaction.

    ``settings.changed`` is recorded only when the flag was not already set.

    Raises:
        StoreError: The store could not be read or written; nothing was recorded.
    """
    previous, _ = store.update(UI_KEY, {WELCOMED_FIELD: True})
    before = previous.get(WELCOMED_FIELD) if isinstance(previous, dict) else None
    if before is not True:
        observability.emit(
            CHANGED_EVENT,
            component=Component.API,
            actor="bruno",
            status="updated",
            payload={"key": UI_KEY, WELCOMED_FIELD: True},
        )
    return Welcomed(welcomed=True)


def _welcome(store: SettingsRepository) -> JSONResponse:
    try:
        return _respond(write_welcomed(store))
    except StoreError:  # the store's message is not the client's
        return _store_failed()


def _read(store: SettingsRepository) -> JSONResponse:
    try:
        return _respond(read_ui(store))
    except StoreError:  # the store's message is not the client's
        return _store_failed()


def _write(store: SettingsRepository, choice: ThemeChoice) -> JSONResponse:
    try:
        return _respond(write_theme(store, choice))
    except StoreError:  # the store's message is not the client's
        return _store_failed()


def refused(request: Request) -> JSONResponse | None:
    """Refuse a request without the app's client header, or sent from another site."""
    return guard.refused(
        request,
        (APP_CLIENT_VALUE,),
        header_message=APP_FORBIDDEN_MESSAGE,
        site_message=CROSS_SITE_MESSAGE,
    )


def parse_choice(raw: bytes) -> ThemeChoice | None:
    """The pick in ``raw``, or ``None`` when it is not exactly ``{theme}`` with a valid value."""
    if len(raw) > MAX_BODY_BYTES:
        return None
    try:
        return ThemeChoice.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def build_settings_router(store: SettingsRepository) -> APIRouter:
    """Build the settings routes around ``store``.

    Args:
        store: The injected settings repository.

    Returns:
        The router. The blocking store calls run in the thread pool.
    """
    router = APIRouter()

    @router.get(UI_PATH, response_model=UiSettingsEnvelope, responses=error_responses(HTTP_ERROR))
    def read() -> JSONResponse:
        return _read(store)

    @router.put(
        UI_PATH,
        response_model=ThemeChoiceEnvelope,
        responses=ERROR_RESPONSES,
        openapi_extra=PUT_BODY,
    )
    async def write(request: Request) -> JSONResponse:
        refusal = refused(request)
        if refusal is not None:
            return refusal
        choice = parse_choice(await request.body())
        if choice is None:
            return failure(INVALID_INPUT, INVALID_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_write, store, choice)

    @router.put(
        WELCOMED_PATH,
        response_model=WelcomedEnvelope,
        responses=error_responses(HTTP_FORBIDDEN, HTTP_ERROR),
    )
    async def welcome(request: Request) -> JSONResponse:
        refusal = refused(request)
        if refusal is not None:
            return refusal
        return await run_in_threadpool(_welcome, store)

    return router
