"""The ``{ok, data, error, meta}`` response envelope every JSON route answers with.

:class:`ApiError` and :class:`ErrorEnvelope` are its typed forms for the OpenAPI schema, so the
frontend's generated types name them.
"""

from typing import Any

from pydantic import BaseModel, JsonValue


class ApiError(BaseModel):
    """The ``error`` of an envelope: a stable code and a message naming the remedy."""

    code: str
    message: str


class ErrorEnvelope(BaseModel):
    """The envelope of a refused or failed request."""

    ok: bool
    data: None
    error: ApiError
    meta: dict[str, JsonValue]


def envelope(
    *,
    ok: bool,
    data: object = None,
    error: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``{ok, data, error, meta}`` response envelope."""
    return {"ok": ok, "data": data, "error": error, "meta": {} if meta is None else meta}
