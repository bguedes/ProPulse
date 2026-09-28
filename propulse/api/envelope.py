"""The ``{ok, data, error, meta}`` response envelope every JSON route answers with.

:class:`ApiError`, :class:`Envelope` and :class:`ErrorEnvelope` are its typed forms for the
OpenAPI schema, so the frontend's generated types name them. Every route's named envelope
subclasses ``Envelope[T]`` with only its docstring, so they are one model; :class:`ErrorEnvelope`
stays its own, since its ``error`` is required.
"""

from typing import Any

from pydantic import BaseModel, JsonValue


class ApiError(BaseModel):
    """The ``error`` of an envelope: a stable code and a message naming the remedy.

    ``detail`` lists the offending strings when the error has some to show, as
    ``cv_not_faithful`` does (the strings the CV import could not trace to the CV); it is
    absent otherwise.
    """

    code: str
    message: str
    detail: list[str] | None = None


class Envelope[T](BaseModel):
    """The envelope of a route whose ``data`` is a ``T``."""

    ok: bool
    data: T | None
    error: ApiError | None
    meta: dict[str, JsonValue]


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
    error: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``{ok, data, error, meta}`` response envelope."""
    return {"ok": ok, "data": data, "error": error, "meta": {} if meta is None else meta}
