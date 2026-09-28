"""The Watcher's settings file, ``watcher.toml``: strict loading and validation at boot (2.3).

It holds non-personal settings only: the IMAP host and TLS port, the folder, the alert senders,
the schedule, its time zone and how far back the first run reads. The address and the app
password arrive in the environment (:class:`propulse.config.settings.Settings`). Loading fails
on the first problem with a :class:`WatcherConfigError`, a :class:`ModelConfigError` so boot
exits 5 on it too, whose one-line message names the key and the fix.
"""

import re
import tomllib
from pathlib import Path
from typing import Annotated, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator

from propulse.config.providers import ModelConfigError
from propulse.domain.watcher import MAX_LOOKBACK_DAYS

DEFAULT_WATCHER_PATH: Final = Path(__file__).with_name("watcher.toml")
TLS_PORT: Final = 993
MAX_FIRST_RUN_DAYS: Final = MAX_LOOKBACK_DAYS
HOST_PATTERN: Final = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
SENDER_PATTERN: Final = re.compile(r"[a-z0-9._+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+")
TIME_PATTERN: Final = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
SENDER_DOMAIN: Final = "linkedin.com"
"""The only domain whose alerts can authenticate: the parser requires ``dmarc=pass`` for it."""
FOLDER_PATTERN: Final = r"^[ -~]{1,100}$"
"""Printable ASCII only: the folder is sent as a quoted IMAP string."""


class WatcherConfigError(ModelConfigError):
    """``watcher.toml`` is not valid; the message names the key and the fix."""


class WatcherConfig(BaseModel):
    """The validated Watcher settings.

    Attributes:
        host: The IMAP server's host name.
        port: 993; the connection is always TLS.
        folder: The folder read, ``INBOX`` by default.
        senders: The alert senders, lowercase, each at ``linkedin.com`` (the only domain whose
            mail can authenticate); every other message is ignored.
        schedule: The daily run times, ``HH:MM``, in ``timezone``.
        timezone: The IANA time zone of ``schedule``.
        first_run_days: How many days back the first run reads.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: Annotated[str, Field(pattern=HOST_PATTERN, max_length=253)]
    port: StrictInt
    folder: Annotated[str, Field(pattern=FOLDER_PATTERN)]
    senders: Annotated[tuple[str, ...], Field(min_length=1)]
    schedule: Annotated[tuple[str, ...], Field(min_length=1)]
    timezone: str
    first_run_days: Annotated[StrictInt, Field(ge=1, le=MAX_FIRST_RUN_DAYS)]

    @field_validator("port")
    @classmethod
    def _tls_only(cls, value: int) -> int:
        if value != TLS_PORT:
            raise ValueError(f"must be {TLS_PORT}: the mailbox is read over TLS only")
        return value

    @field_validator("senders")
    @classmethod
    def _senders(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for sender in value:
            if SENDER_PATTERN.fullmatch(sender) is None:
                raise ValueError("each sender must be a lowercase e-mail address")
            if sender.rpartition("@")[2] != SENDER_DOMAIN:
                raise ValueError(
                    f"{sender} is not at {SENDER_DOMAIN}: only LinkedIn's alerts can "
                    "authenticate, so its mail would always be left aside; remove it"
                )
        if len(set(value)) != len(value):
            raise ValueError("each sender must be listed once")
        return value

    @field_validator("schedule")
    @classmethod
    def _schedule(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for moment in value:
            if TIME_PATTERN.fullmatch(moment) is None:
                raise ValueError("each time must be HH:MM, from 00:00 to 23:59")
        if len(set(value)) != len(value):
            raise ValueError("each time must be listed once")
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):  # OSError: a zoneinfo directory
            raise ValueError("must be an IANA time zone name, such as Europe/Paris") from None
        return value


def _fail(path: Path, message: str) -> WatcherConfigError:
    return WatcherConfigError(f"{path.name}: {message}")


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


def load_watcher_config(path: Path = DEFAULT_WATCHER_PATH) -> WatcherConfig:
    """Read and validate ``watcher.toml``.

    Args:
        path: The settings file; the one shipped next to this module by default.

    Returns:
        The validated settings.

    Raises:
        WatcherConfigError: The file is unreadable or invalid; the message names the key.
    """
    document = _read(path)
    unknown = sorted(set(document) - set(WatcherConfig.model_fields))
    if unknown:
        raise _fail(path, f"unknown key {unknown[0]!r}: remove it")
    try:
        return WatcherConfig.model_validate(document)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = str(first["loc"][0]) if first["loc"] else "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        message = str(first["msg"]).removeprefix("Value error, ")
        raise _fail(path, f"key {key!r} {problem}: {message}") from None
