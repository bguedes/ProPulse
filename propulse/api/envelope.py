"""The ``{ok, data, error, meta}`` response envelope every JSON route answers with."""

from typing import Any


def envelope(
    *,
    ok: bool,
    data: object = None,
    error: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``{ok, data, error, meta}`` response envelope."""
    return {"ok": ok, "data": data, "error": error, "meta": {} if meta is None else meta}
