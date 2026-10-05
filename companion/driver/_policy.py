"""Which URLs the driver may open: a fixed production floor, then the host policy.

Every URL the driver would open, and every page URL it finds itself on, is parsed with
``urllib.parse`` and normalised with IDNA into an :class:`Origin` (scheme, host, port). The
production floor admits only ``https`` on a public DNS name: no IP literal, no ``localhost``, no
``host.docker.internal`` or other Docker or ``.internal`` names, no ``.local``, no single-label
host, and no character outside ``a-z``, ``0-9``, ``-`` and ``.``. The host policy is asked only
after the floor admits.

Production passes :data:`EMPLOYER_ATS` (story 6.2): the form hosts of ADR-0008's five ATS
families, declared in :mod:`propulse.domain.form_hosts`, and nothing else. It takes nothing but
the scheme, the host and the port, so no registry entry, file, setting or variable can widen it.
The job-board denylist is asked by the driver itself before the floor and the policy, whatever
policy it was given. :data:`REFUSE_ALL` stays for tests and seams. The tests inject a policy that
admits only their loopback fixture server, and bypass the floor through the driver's explicit
``floor`` constructor seam; both live under ``tests/``, and no setting or variable can lower the
floor.
"""

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from propulse.domain.form_hosts import form_host_verdict

HTTPS: Final = "https"
_HOST_CHARACTERS: Final = re.compile(r"^[a-z0-9.-]+$")
_REFUSED_NAMES: Final = frozenset(
    {"localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal"}
)
_REFUSED_SUFFIXES: Final = (".localhost", ".internal", ".local", ".localdomain", ".home.arpa")


@dataclass(frozen=True)
class Origin:
    """A parsed URL's scheme, IDNA-normalised host and explicit port."""

    scheme: str
    host: str
    port: int | None


type HostPolicy = Callable[[str, str, int | None], bool]
"""Whether the driver may open a URL with this scheme, host and port."""

type HostFloor = Callable[[Origin], bool]
"""The fixed check every origin passes before the host policy is asked."""


def origin_of(url: str) -> Origin | None:
    """The origin of ``url``, or ``None`` when it does not parse cleanly."""
    try:
        parts = urlsplit(url.strip())
        raw = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not raw or parts.username is not None or parts.password is not None:
        return None
    try:
        host = raw.rstrip(".").encode("idna").decode("ascii").lower()
        readable = host.encode("ascii").decode("idna")  # a broken punycode label fails here
    except UnicodeError:
        return None
    if not readable or any(not label for label in readable.split(".")):
        return None
    if not host or not _HOST_CHARACTERS.fullmatch(host):
        return None
    return Origin(parts.scheme.lower(), host, port)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host.replace(".", "").isdigit()  # a decimal or dotted numeric spelling
    return True


def production_floor(origin: Origin) -> bool:
    """Whether ``origin`` may be opened at all: https, on a public DNS name."""
    host = origin.host
    if origin.scheme != HTTPS or "." not in host or _is_ip_literal(host):
        return False
    if host in _REFUSED_NAMES or host.endswith(_REFUSED_SUFFIXES):
        return False
    labels = host.split(".")
    return all(labels) and not labels[-1].isdigit()


def _refuse_every_host(scheme: str, host: str, port: int | None) -> bool:
    """Refuse every URL, whatever it is."""
    del scheme, host, port
    return False


REFUSE_ALL: Final[HostPolicy] = _refuse_every_host
"""The fail-closed policy for tests and seams: every host is refused, so no window ever opens."""


def _employer_ats(scheme: str, host: str, port: int | None) -> bool:
    """Admit exactly the employer-ATS form hosts over https on the default port."""
    return form_host_verdict(scheme, host, port).admitted


EMPLOYER_ATS: Final[HostPolicy] = _employer_ats
"""The production policy: ADR-0008's five ATS families' form hosts, declared in code."""
