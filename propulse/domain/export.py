"""What leaves ProPulse for an application form (AD-15, AD-19): the clipboard block and the file.

:class:`ExportResult` is what writing the adapted CV to disk produced: the path Bruno's file
picker needs (the **host** path) and the file's hash. :class:`ClipboardBlock` is the text the
browser puts on the clipboard, in the AD-15 form: one ``--- Label ---`` line, then its value,
ending with the host path of the exported CV.

Values come from the CV header only. A value the header does not hold is an empty line under
its label; nothing is ever invented.
"""

import re
from collections.abc import Iterable
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvHeader

NAME_LABEL: Final = "Name"
EMAIL_LABEL: Final = "Email"
LINKEDIN_LABEL: Final = "LinkedIn URL"
CV_PATH_LABEL: Final = "Adapted CV filepath"
LINKEDIN_HOST: Final = "linkedin.com"
_EMAIL: Final = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_URL: Final = re.compile(r"https?://\S+", re.IGNORECASE)
_WHITESPACE: Final = re.compile(r"\s+")
_LINE_BREAKS: Final = re.compile(r"[\r\n\v\f\x85\u2028\u2029]+")
_TRAILING: Final = ".,;)]>"
_LEADING: Final = "([<"
_SCHEME: Final = re.compile(r"^https?://", re.IGNORECASE)
DEFAULT_SCHEME: Final = "https://"


def _one_line(value: str) -> str:
    """``value`` with its whitespace collapsed, so it cannot break the block's lines."""
    return _WHITESPACE.sub(" ", value).strip()


def first_email(contacts: Iterable[str]) -> str:
    """The first email address among ``contacts``, or ``""``."""
    for contact in contacts:
        found = _EMAIL.search(contact)
        if found is not None:
            return found.group(0)
    return ""


def _no_line_breaks(value: str) -> str:
    """``value`` with each run of line breaks replaced by a space; other spacing is kept."""
    return _LINE_BREAKS.sub(" ", value).strip()


def _tokens(contacts: Iterable[str]) -> list[str]:
    """Whitespace-separated contact parts, without enclosing punctuation."""
    parts = (token for contact in contacts for token in contact.split())
    stripped = (token.lstrip(_LEADING).rstrip(_TRAILING) for token in parts)
    return [token for token in stripped if token]


def _with_scheme(link: str) -> str:
    return link if _SCHEME.match(link) else DEFAULT_SCHEME + link


def profile_link(contacts: Iterable[str]) -> str:
    """The first contact token containing ``linkedin.com``, else the first http(s) URL, or ``""``.

    A token is a whitespace-separated part of a contact, so a label such as ``LinkedIn:`` is
    left out; enclosing punctuation is dropped, and an email address is never a link. A
    LinkedIn link written without a scheme gets ``https://``.
    """
    tokens = [token for token in _tokens(contacts) if _EMAIL.fullmatch(token) is None]
    for token in tokens:
        if LINKEDIN_HOST in token.casefold():
            return _with_scheme(token)
    for token in tokens:
        if _URL.fullmatch(token) is not None:
            return token
    return ""


class ExportResult(BaseModel):
    """What exporting the adapted CV produced.

    Attributes:
        host_path: Where the file is on Bruno's machine (Windows or POSIX form), or its
            container path when the host data directory is unknown.
        file_hash: The short hash of the file's bytes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_path: str
    file_hash: str


class ClipboardBlock(BaseModel):
    """The labelled block copied into an application form (AD-15).

    Attributes:
        name: The CV header's name.
        email: Its first email address, or ``""``.
        linkedin_url: Its LinkedIn link, else its first http(s) URL, or ``""``.
        cv_path: The host path of the exported CV.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    email: str
    linkedin_url: str
    cv_path: str

    @classmethod
    def of(cls, header: CvHeader, host_path: str) -> "ClipboardBlock":
        """The block of ``header`` and the exported file's host path.

        The path keeps its spaces and tabs; only a line break, which would split the block, is
        replaced.
        """
        return cls(
            name=_one_line(header.name),
            email=first_email(header.contacts),
            linkedin_url=profile_link(header.contacts),
            cv_path=_no_line_breaks(host_path),
        )

    def text(self) -> str:
        """The block: ``--- Label ---`` then the value, one per line, the CV path last."""
        pairs = (
            (NAME_LABEL, self.name),
            (EMAIL_LABEL, self.email),
            (LINKEDIN_LABEL, self.linkedin_url),
            (CV_PATH_LABEL, self.cv_path),
        )
        return "\n".join(f"--- {label} ---\n{value}" for label, value in pairs)
