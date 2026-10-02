"""The careers fetcher's settings, ``careers.toml``: strict loading and validation at boot (8.2).

It holds the request discipline's tunables only (ADR-0010): the per-host cap per run, the
minimum spacing between two requests to one host, the timeout, the largest body read and how
long a sitemap stays fresh in the cache. The hosts are never written here: they derive from the
employer registry. Loading fails on the first problem with a :class:`CareersConfigError`, a
:class:`ModelConfigError` so boot exits 5 on it too, whose one-line message names the key and
the fix.
"""

import tomllib
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from propulse.config.providers import ModelConfigError

DEFAULT_CAREERS_PATH: Final = Path(__file__).with_name("careers.toml")
MIN_INTERVAL_FLOOR: Final = 1.0
"""ADR-0010: at least a second between two requests to one host."""
MAX_INTERVAL_SECONDS: Final = 60.0
MAX_REQUESTS_PER_HOST: Final = 10_000
MAX_TIMEOUT_SECONDS: Final = 120.0
MAX_BODY_BYTES: Final = 100_000_000
MAX_SITEMAP_TTL_HOURS: Final = 24 * 7


class CareersConfigError(ModelConfigError):
    """``careers.toml`` is not valid; the message names the key and the fix."""


class CareersConfig(BaseModel):
    """The validated fetcher settings.

    Attributes:
        max_requests_per_host: Requests one run may send to one host, ``robots.txt`` included.
        min_interval_seconds: The least time between two requests to one host, at least 1 s; a
            larger ``Crawl-delay`` in the host's ``robots.txt`` wins.
        timeout_seconds: One request's timeout.
        max_body_bytes: The largest body read; a larger one is ``too_large``.
        sitemap_ttl_hours: How long a cached sitemap is served without a request.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_requests_per_host: Annotated[StrictInt, Field(ge=1, le=MAX_REQUESTS_PER_HOST)]
    min_interval_seconds: Annotated[
        float, Field(strict=True, ge=MIN_INTERVAL_FLOOR, le=MAX_INTERVAL_SECONDS)
    ]
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=MAX_TIMEOUT_SECONDS)]
    max_body_bytes: Annotated[StrictInt, Field(ge=1, le=MAX_BODY_BYTES)]
    sitemap_ttl_hours: Annotated[StrictInt, Field(ge=1, le=MAX_SITEMAP_TTL_HOURS)]


def _fail(path: Path, message: str) -> CareersConfigError:
    return CareersConfigError(f"{path.name}: {message}")


def _read(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as err:
        raise _fail(path, f"could not be read ({type(err).__name__}): restore the file") from None
    except tomllib.TOMLDecodeError:
        raise _fail(path, "is not valid TOML: fix its syntax") from None
    except UnicodeDecodeError:
        raise _fail(path, "is not UTF-8 text: save it as UTF-8") from None


def load_careers_config(path: Path = DEFAULT_CAREERS_PATH) -> CareersConfig:
    """Read and validate ``careers.toml``.

    Args:
        path: The settings file; the one shipped next to this module by default.

    Returns:
        The validated settings.

    Raises:
        CareersConfigError: The file is unreadable or invalid; the message names the key.
    """
    document = _read(path)
    unknown = sorted(set(document) - set(CareersConfig.model_fields))
    if unknown:
        raise _fail(path, f"unknown key {unknown[0]!r}: remove it")
    try:
        return CareersConfig.model_validate(document)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = str(first["loc"][0]) if first["loc"] else "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        message = str(first["msg"]).removeprefix("Value error, ")
        raise _fail(path, f"key {key!r} {problem}: {message}") from None
