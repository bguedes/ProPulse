"""What leaves ProPulse for an application form (AD-15, AD-19): the clipboard block and the file.

:class:`ExportResult` is what writing the adapted CV to disk produced: the path Bruno's file
picker needs (the **host** path) of the ``.docx``, the file's hash, and the host path and hash
of the ``.pdf`` beside it. :class:`ClipboardBlock` is the text the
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
from propulse.domain.hosts import host_of, is_on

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
_GLUED_LABEL: Final = re.compile(r"^[A-Za-z][\w-]*:(?!//)")
DEFAULT_SCHEME: Final = "https://"
_PHONE: Final = re.compile(r"(?<![\w+(])(?:\(\+|\+|\()?\d[\d ().-]*\d\)?(?!\w)")
_DATE_LIKE: Final = re.compile(
    r"\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}[./-]\d{1,2}[./-]\d{1,2}|\d{4}\s*-\s*\d{4}"
)
_LINK_LIKE: Final = re.compile(r"/|[A-Za-z]\.[A-Za-z]")
MIN_PHONE_DIGITS: Final = 7
MAX_PHONE_DIGITS: Final = 15


def one_line(value: str) -> str:
    """``value`` with its whitespace collapsed, so it cannot break the block's lines."""
    return _WHITESPACE.sub(" ", value).strip()


def first_email(contacts: Iterable[str]) -> str:
    """The first email address among ``contacts``, or ``""``."""
    for contact in contacts:
        found = _EMAIL.search(contact)
        if found is not None:
            return found.group(0)
    return ""


def first_phone(contacts: Iterable[str]) -> str:
    """The first phone number among ``contacts``, as written, or ``""``.

    Email addresses and link-like tokens (anything with a ``/`` or a dotted host) are set aside
    first, so the digits of a profile URL are never read as a phone number. A phone number holds
    7 to 15 digits, optionally led by ``+`` or ``(+``, grouped by spaces, dots, dashes or
    brackets; its brackets are balanced. A date (``12.03.1985``, ``1985-03-12``) or a range of
    years (``2015-2023``) is never a phone number.
    """
    for contact in contacts:
        kept = " ".join(
            token for token in _EMAIL.sub(" ", contact).split() if _LINK_LIKE.search(token) is None
        )
        for found in _PHONE.finditer(kept):
            phone = _balanced(found.group(0))
            digits = sum(char.isdigit() for char in phone)
            date_like = _DATE_LIKE.fullmatch(phone) is not None
            if MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS and not date_like:
                return phone
    return ""


def _balanced(phone: str) -> str:
    """``phone`` without an unmatched bracket at either end (``(06 12`` or ``06 12)``)."""
    while phone.count("(") != phone.count(")"):
        if phone.startswith("(") and phone.count("(") > phone.count(")"):
            phone = phone[1:]
        elif phone.endswith(")") and phone.count(")") > phone.count("("):
            phone = phone[:-1]
        else:
            break
    return phone


def no_line_breaks(value: str) -> str:
    """``value`` with each run of line breaks replaced by a space; other spacing is kept."""
    return _LINE_BREAKS.sub(" ", value).strip()


def _unwrapped(token: str) -> str:
    """``token`` without enclosing punctuation, nor a label glued to it (``LinkedIn:x``)."""
    bare = token.lstrip(_LEADING).rstrip(_TRAILING)
    return _GLUED_LABEL.sub("", bare, count=1).lstrip(_LEADING)


def _tokens(contacts: Iterable[str]) -> list[str]:
    """Whitespace-separated contact parts, without enclosing punctuation or a glued label."""
    parts = (token for contact in contacts for token in contact.split())
    stripped = (_unwrapped(token) for token in parts)
    return [token for token in stripped if token]


def _with_scheme(link: str) -> str:
    return link if _SCHEME.match(link) else DEFAULT_SCHEME + link


def _is_linkedin(host: str) -> bool:
    """Whether ``host`` is ``linkedin.com`` or one of its subdomains."""
    return is_on(host, LINKEDIN_HOST)


def _links(contacts: Iterable[str]) -> list[tuple[str, str]]:
    """The link-like contact tokens and their hosts; an email address is never one."""
    return [
        (token, host)
        for token in _tokens(contacts)
        if _EMAIL.fullmatch(token) is None and (host := host_of(token)) is not None
    ]


def linkedin_link(contacts: Iterable[str]) -> str:
    """The first contact token on a LinkedIn host, with ``https://`` when it had no scheme.

    Unlike :func:`profile_link`, no other URL stands in: ``""`` when the CV has no LinkedIn
    link.
    """
    for token, host in _links(contacts):
        if _is_linkedin(host):
            return _with_scheme(token)
    return ""


def profile_link(contacts: Iterable[str]) -> str:
    """The first contact token on a LinkedIn host, else the first http(s) URL, or ``""``.

    A token is a whitespace-separated part of a contact, so a label such as ``LinkedIn:`` is
    left out, even glued to the link (``LinkedIn:linkedin.com/in/x``); enclosing punctuation is
    dropped. A LinkedIn token is one whose parsed host is ``linkedin.com`` or a subdomain of
    it, so ``notlinkedin.com`` or a query naming LinkedIn is not one. An email address, or a
    link with a user part or a malformed address, is never a link. A LinkedIn link written
    without a scheme gets ``https://``.
    """
    linkedin = linkedin_link(contacts)
    if linkedin:
        return linkedin
    for token, _ in _links(contacts):
        if _URL.fullmatch(token) is not None:
            return token
    return ""


class ExportResult(BaseModel):
    """What exporting the adapted CV produced.

    Attributes:
        host_path: Where the file is on Bruno's machine (Windows or POSIX form), or its
            container path when the host data directory is unknown.
        file_hash: The short hash of the file's bytes.
        pdf_host_path: Where the ``.pdf`` rendered from the same CV is, in the same form, or
            ``""`` when no ``.pdf`` was written.
        pdf_file_hash: The short hash of the ``.pdf``'s bytes, or ``""`` when none was written.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_path: str
    file_hash: str
    pdf_host_path: str = ""
    pdf_file_hash: str = ""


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
            name=one_line(header.name),
            email=first_email(header.contacts),
            linkedin_url=profile_link(header.contacts),
            cv_path=no_line_breaks(host_path),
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
