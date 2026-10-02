"""The employer registry, ``config/employers.toml``: strict loading and validation at boot.

Each ``[[employer]]`` entry declares one employer Bruno targets (ADR-0010): its ``name``, the
company ``aliases`` digests use, its ATS ``kind``, and that kind's identifiers:

- ``phenom``, ``successfactors``, ``generic``: ``sitemaps``, ``https://`` URLs;
- ``workday``: the tenant ``host``, the ``tenant`` and its career ``sites``;
- ``greenhouse``, ``lever``, ``ashby``: the ``board`` slug.

The careers fetcher's hosts are derived from them (:mod:`propulse.domain.employers`), never
written separately. Loading fails on the first problem with an :class:`EmployersConfigError`, a
:class:`ModelConfigError` so boot exits 5 on it too, whose one-line message names the entry and
the fix: an unknown key, a missing identifier, an identifier of another kind, a URL that is not
``https://``, a host on a job board, a name or an alias two entries share. An absent file is an
empty registry and a normal boot. The real file is user configuration, gitignored and mounted
read-only into the container; ``employers.example.toml`` beside it ships the measured employers.
"""

import ipaddress
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from propulse.config.providers import ModelConfigError
from propulse.domain.employers import (
    BOARD_KINDS,
    EMPTY_REGISTRY,
    SITEMAP_KINDS,
    AtsKind,
    Employer,
    EmployerRegistry,
    employer_hosts,
)
from propulse.domain.hosts import is_on
from propulse.domain.job_boards import job_board_of

DEFAULT_EMPLOYERS_PATH: Final = Path(__file__).resolve().parents[2] / "config" / "employers.toml"
"""``config/employers.toml`` at the project root, which is ``/app/config`` in the container."""
EMPLOYER_TABLE: Final = "employer"
HTTPS: Final = "https"
LINE_PATTERN: Final = r"^[^\r\n]*\S[^\r\n]*$"
SLUG_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$"
HOST_PATTERN: Final = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
_SPACES: Final = re.compile(r"\s+")
MAX_URL_LENGTH: Final = 2048
WORKDAY_DOMAIN: Final = "myworkdayjobs.com"
NOT_AN_IP: Final = "must be a host name, not an IP address"

KIND_KEYS: Final[Mapping[AtsKind, frozenset[str]]] = MappingProxyType(
    {
        **dict.fromkeys(SITEMAP_KINDS, frozenset({"sitemaps"})),
        AtsKind.WORKDAY: frozenset({"host", "tenant", "sites"}),
        **dict.fromkeys(BOARD_KINDS, frozenset({"board"})),
    }
)
"""The identifiers each kind needs: every one is required, and no other kind's is accepted."""
IDENTIFIER_KEYS: Final = frozenset().union(*KIND_KEYS.values())

type Line = Annotated[str, Field(min_length=1, max_length=200, pattern=LINE_PATTERN)]
type Slug = Annotated[str, Field(pattern=SLUG_PATTERN)]
type Url = Annotated[str, Field(min_length=1, max_length=MAX_URL_LENGTH, pattern=LINE_PATTERN)]


class EmployersConfigError(ModelConfigError):
    """``employers.toml`` is not valid; the message names the entry and the fix."""


class EmployerRow(BaseModel):
    """One ``[[employer]]`` entry as written; the kind's identifiers are checked afterwards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Line
    aliases: Annotated[tuple[Line, ...], Field(min_length=1)]
    kind: AtsKind
    sitemaps: Annotated[tuple[Url, ...], Field(min_length=1)] | None = None
    host: Line | None = None
    tenant: Slug | None = None
    sites: Annotated[tuple[Slug, ...], Field(min_length=1)] | None = None
    board: Slug | None = None


def _label(path: Path) -> str:
    """``config/employers.toml``: the file and its folder, never a full host path."""
    return f"{path.parent.name}/{path.name}" if path.parent.name else path.name


def _fail(path: Path, message: str) -> EmployersConfigError:
    return EmployersConfigError(f"{_label(path)}: {message}")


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


def _where(raw: Mapping[str, object], index: int) -> str:
    """``entry 'Thales'``, or ``entry #3`` when the entry has no usable name."""
    name = raw.get("name")
    usable = isinstance(name, str) and name.strip() and re.search(r"[\r\n]", name) is None
    return f"entry {name!r}" if usable else f"entry #{index}"


def _row(path: Path, where: str, raw: Mapping[str, object]) -> EmployerRow:
    unknown = sorted(set(raw) - set(EmployerRow.model_fields))
    if unknown:
        raise _fail(path, f"{where} has the unknown key {unknown[0]!r}: remove it")
    try:
        return EmployerRow.model_validate(raw)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = str(first["loc"][0]) if first["loc"] else "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        raise _fail(path, f"{where} key {key!r} {problem}: {first['msg']}") from None


def _is_ip(host: str) -> bool:
    """Whether ``host`` is an IP address, or has only numeric labels as one does."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return all(label.isdigit() for label in host.split("."))
    return True


def _url_problem(value: str) -> str | None:
    """Why ``value`` cannot be a sitemap URL; ``None`` when it can."""
    try:
        parts = urlsplit(value)
        _ = parts.port  # an invalid port raises here
    except ValueError:
        return "is not a URL"
    if parts.scheme != HTTPS:
        return "must start with https://"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "must not carry credentials"
    if parts.hostname and _is_ip(parts.hostname):
        return NOT_AN_IP
    if not parts.hostname or HOST_PATTERN.fullmatch(parts.hostname) is None:
        return "has no valid host"
    if parts.fragment or "#" in value or "\\" in value or re.search(r"\s", value):
        return "must not hold a fragment, a backslash or whitespace"
    return None


def _check_identifiers(path: Path, where: str, row: EmployerRow) -> None:
    needed = KIND_KEYS[row.kind]
    kind = row.kind.value
    for key in sorted(needed):
        if getattr(row, key) is None:
            raise _fail(path, f"{where} (kind {kind!r}) needs the key {key!r}: add it")
    for key in sorted(IDENTIFIER_KEYS - needed):
        if getattr(row, key) is not None:
            raise _fail(path, f"{where} key {key!r} does not apply to kind {kind!r}: remove it")
    for url in row.sitemaps or ():
        problem = _url_problem(url)
        if problem is not None:
            raise _fail(path, f"{where} sitemap {url!r} {problem}: fix it")
    if row.host is not None:
        _check_workday_host(path, where, row.host)


def _check_workday_host(path: Path, where: str, host: str) -> None:
    if _is_ip(host):
        raise _fail(path, f"{where} key 'host' {NOT_AN_IP}: fix it")
    if HOST_PATTERN.fullmatch(host) is None:
        raise _fail(path, f"{where} key 'host' must be a lowercase host name, no scheme: fix it")
    if not is_on(host, WORKDAY_DOMAIN):
        raise _fail(path, f"{where} key 'host' must be on {WORKDAY_DOMAIN}: fix it")


def _employer(path: Path, index: int, raw: object) -> Employer:
    if not isinstance(raw, dict):
        raise _fail(path, f"entry #{index} must be a table of keys")
    where = _where(raw, index)
    row = _row(path, where, raw)
    _check_identifiers(path, where, row)
    employer = Employer(
        name=row.name,
        aliases=row.aliases,
        kind=row.kind,
        sitemaps=row.sitemaps or (),
        host=row.host,
        tenant=row.tenant,
        sites=row.sites or (),
        board=row.board,
    )
    for host in sorted(employer_hosts(employer)):
        board = job_board_of(host)
        if board is not None:
            raise _fail(
                path, f"{where} points at {board}, a job board ProPulse never reads: remove it"
            )
    return employer


def _key(text: str) -> str:
    """A name or an alias as compared: case-insensitive, whitespace collapsed."""
    return _SPACES.sub(" ", text.strip()).casefold()


def _check_unique(path: Path, employers: tuple[Employer, ...]) -> None:
    names: frozenset[str] = frozenset()
    owners: Mapping[str, str] = MappingProxyType({})
    for employer in employers:
        if _key(employer.name) in names:
            raise _fail(path, f"entry {employer.name!r} is declared twice: keep one entry")
        names = names | {_key(employer.name)}
        own: frozenset[str] = frozenset()
        for alias in employer.aliases:
            if _key(alias) in own:
                raise _fail(
                    path, f"entry {employer.name!r} lists the alias {alias!r} twice: keep one"
                )
            own = own | {_key(alias)}
            owner = owners.get(_key(alias))
            if owner is not None:
                raise _fail(
                    path,
                    f"entry {employer.name!r} alias {alias!r} is already an alias of entry "
                    f"{owner!r}: keep it in one entry",
                )
            owners = MappingProxyType({**owners, _key(alias): employer.name})


def load_employers(path: Path = DEFAULT_EMPLOYERS_PATH) -> EmployerRegistry:
    """Read and validate the employer registry.

    Args:
        path: The registry file; ``config/employers.toml`` at the project root by default.

    Returns:
        The validated registry; empty when the file does not exist.

    Raises:
        EmployersConfigError: The file is unreadable or invalid; the message names the entry.
    """
    try:
        present = path.exists()
    except OSError as err:  # EACCES on the folder: exists() raises instead of answering
        raise _fail(path, f"could not be read ({type(err).__name__}): restore the file") from None
    if not present:
        return EMPTY_REGISTRY
    document = _read(path)
    unknown = sorted(set(document) - {EMPLOYER_TABLE})
    if unknown:
        raise _fail(path, f"unknown top-level key {unknown[0]!r}: remove it")
    table = document.get(EMPLOYER_TABLE, [])
    if not isinstance(table, list):
        raise _fail(path, "[[employer]] must be an array of tables, one per employer")
    employers = tuple(_employer(path, index, raw) for index, raw in enumerate(table, start=1))
    _check_unique(path, employers)
    return EmployerRegistry(employers=employers)
