"""The host of a URL written as a string, parsed without ``urllib`` (the domain may not import it).

Shared by the clipboard block's LinkedIn match (:mod:`propulse.domain.export`) and the ATS
registry (:mod:`propulse.domain.ats`). Nothing here fetches or resolves anything.
"""

import re
from typing import Final

_SCHEME: Final = re.compile(r"^https?://", re.IGNORECASE)
_AUTHORITY_END: Final = re.compile(r"[/?#\\]")


def host_of(token: str) -> str | None:
    """The host of ``token`` read as an http(s) URL, the scheme optional, lower-cased.

    The authority runs from after the scheme to the first ``/``, ``?``, ``#`` or backslash; the
    port is dropped.

    Returns:
        The host, or ``None`` when ``token`` is no usable link: its authority carries a user
        part, as an email address does, or an unclosed IPv6 bracket.
    """
    rest = _SCHEME.sub("", token, count=1)
    authority = _AUTHORITY_END.split(rest, maxsplit=1)[0]
    if "@" in authority:
        return None
    if authority.startswith("["):
        end = authority.find("]")
        return None if end < 0 else authority[: end + 1].casefold()
    return authority.split(":", 1)[0].rstrip(".").casefold()


def is_on(host: str, domain: str) -> bool:
    """Whether ``host`` is ``domain`` or one of its subdomains (``notdomain`` is not)."""
    return host == domain or host.endswith("." + domain)
