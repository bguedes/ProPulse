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
from propulse.api.cv import (
    APP_CLIENT_VALUE,
    APP_FORBIDDEN_MESSAGE,
    CLIENT_HEADER,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    NO_STORE,
    STORE_FAILED,
)
from propulse.api.envelope import envelope
from propulse.api.package import FETCH_SITE_HEADER, SAME_ORIGIN
from propulse.domain.components import Component
from propulse.ports.errors import StoreError
from propulse.ports.settings import SettingsRepository

UI_PATH: Final = "/api/settings/ui"
UI_KEY: Final = "ui"
THEME_FIELD: Final = "theme"
CHANGED_EVENT: Final = "settings.changed"
INVALID_INPUT: Final = "invalid_input"
FORBIDDEN: Final = "forbidden"
STORE_UNAVAILABLE: Final = "store_unavailable"
MAX_BODY_BYTES: Final = 1_000
HTTP_OK: Final = 200
HTTP_INVALID: Final = 422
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


class ApiError(BaseModel):
    """The ``error`` of an envelope: a stable code and a message naming the remedy."""

    code: str
    message: str


class UiSettingsEnvelope(BaseModel):
    """The envelope of ``GET /api/settings/ui``."""

    ok: bool
    data: UiSettings | None
    error: ApiError | None
    meta: dict[str, JsonValue]


class ThemeChoiceEnvelope(BaseModel):
    """The envelope of ``PUT /api/settings/ui``: the stored pick."""

    ok: bool
    data: ThemeChoice | None
    error: ApiError | None
    meta: dict[str, JsonValue]


class ErrorEnvelope(BaseModel):
    """The envelope of a refused or failed request."""

    ok: bool
    data: None
    error: ApiError
    meta: dict[str, JsonValue]


ERROR_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    HTTP_FORBIDDEN: {"model": ErrorEnvelope},
    HTTP_INVALID: {"model": ErrorEnvelope},
    HTTP_ERROR: {"model": ErrorEnvelope},
}
PUT_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ThemeChoice"}}},
    }
}


def _respond(
    *, data: BaseModel | None = None, error: tuple[str, str] | None = None, status: int = HTTP_OK
) -> JSONResponse:
    body = envelope(
        ok=error is None,
        data=None if data is None else data.model_dump(mode="json"),
        error=None if error is None else {"code": error[0], "message": error[1]},
    )
    return JSONResponse(body, status_code=status, headers=NO_STORE)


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


def _read(store: SettingsRepository) -> JSONResponse:
    try:
        return _respond(data=read_ui(store))
    except StoreError:  # the store's message is not the client's
        return _respond(error=(STORE_UNAVAILABLE, STORE_FAILED), status=HTTP_ERROR)


def _write(store: SettingsRepository, choice: ThemeChoice) -> JSONResponse:
    try:
        return _respond(data=write_theme(store, choice))
    except StoreError:  # the store's message is not the client's
        return _respond(error=(STORE_UNAVAILABLE, STORE_FAILED), status=HTTP_ERROR)


def refused(request: Request) -> JSONResponse | None:
    """Refuse a request without the app's client header, or sent from another site."""
    if request.headers.get(CLIENT_HEADER) != APP_CLIENT_VALUE:
        return _respond(error=(FORBIDDEN, APP_FORBIDDEN_MESSAGE), status=HTTP_FORBIDDEN)
    site = request.headers.get(FETCH_SITE_HEADER)
    if site is not None and site != SAME_ORIGIN:
        return _respond(error=(FORBIDDEN, CROSS_SITE_MESSAGE), status=HTTP_FORBIDDEN)
    return None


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

    @router.get(
        UI_PATH, response_model=UiSettingsEnvelope, responses={HTTP_ERROR: {"model": ErrorEnvelope}}
    )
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
            return _respond(error=(INVALID_INPUT, INVALID_MESSAGE), status=HTTP_INVALID)
        return await run_in_threadpool(_write, store, choice)

    return router
