"""The field list an application form is expected to ask for (story 3.3).

The registry maps the host of an Offer's apply URL, read as a string and never fetched, to an
:class:`AtsTarget`: the ATS type, where the list comes from (``anticipated``: the registry, not
the form) and the ordered :class:`ExpectedField` s that ATS usually asks for, each with its
kind and character budget. A host the registry does not know gives an unrecognised target with
a generic list, every field ``uncertain``; the warning that goes with it blocks nothing.

The list is computed on read, never stored, and no model infers it. :func:`with_values` fills
each identity, contact and link field from the confirmed CV header, and the CV file field with
the host path the export writes to; a field with nothing to fill keeps ``value = ""``.

Story 6.4 adds ``observed`` lists read from the form itself
(:mod:`propulse.domain.observed_fields`). :class:`AtsTarget` and :class:`ExpectedField` keep
one shape, told apart by ``confidence``, never by type (AD-19): an observed field may also carry
its ``required`` flag, the driver's ``reference`` and the :class:`ValueSlot` that fills it, and
an observed target its host and time. A target never mixes the two: every field's
``confidence`` is the target's ``source`` (AD-7, never silently merged).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, model_validator

from propulse.domain.cv import CvHeader
from propulse.domain.export import (
    first_email,
    first_phone,
    linkedin_link,
    no_line_breaks,
    one_line,
)
from propulse.domain.hosts import host_of, is_on

REGISTRY_VERSION: Final = "1"
"""Bumped whenever a field list or a host pattern changes, so a frozen snapshot names its list."""
SHORT_ANSWER_BUDGET: Final = 500
"""The default budget of a short open question (``Why this role?``)."""
LONG_ANSWER_BUDGET: Final = 2000
"""The default budget of a cover-letter-like open question."""
NAME_BUDGET: Final = 100
CONTACT_BUDGET: Final = 255
LINK_BUDGET: Final = 255
FILE_BUDGET: Final = 260
"""A file field's value is the CV's host path; 260 is the classic Windows path limit."""
CHOICE_BUDGET: Final = 100
FACT_BUDGET: Final = 255
"""A short factual value without a `maxlength` (a salary, a notice period, a city)."""
NAME_SEPARATOR: Final = " "
SURNAME_FIRST_SEPARATOR: Final = ","
"""``Example, Alex``: the surname, a comma, then the given names."""
MIN_SURNAME_LETTERS: Final = 2


@unique
class AtsType(StrEnum):
    """The applicant tracking systems the registry knows, and ``unknown`` for any other host."""

    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    WORKDAY = "workday"
    SMARTRECRUITERS = "smartrecruiters"
    ASHBY = "ashby"
    PERSONIO = "personio"
    JOIN = "join"
    UNKNOWN = "unknown"


@unique
class FieldKind(StrEnum):
    """What a field asks for; closed, the discriminator story 3.8 reads (R-31).

    ``open_question`` fields are the ones that get a drafted answer.
    """

    IDENTITY = "identity"
    CONTACT = "contact"
    LINK = "link"
    FILE = "file"
    OPEN_QUESTION = "open_question"
    CHOICE = "choice"
    FACT = "fact"
    """A short factual value Bruno answers himself (a salary, a notice period, a city, a date);
    never drafted (story 6.4)."""


@unique
class Confidence(StrEnum):
    """Where a field list comes from.

    ``anticipated`` from the registry, ``observed`` from the form itself (story 6.4).
    """

    ANTICIPATED = "anticipated"
    OBSERVED = "observed"


@unique
class ValueSlot(StrEnum):
    """Which CV value fills a field."""

    FIRST_NAME = "first_name"
    LAST_NAME = "last_name"
    FULL_NAME = "full_name"
    EMAIL = "email"
    PHONE = "phone"
    LINKEDIN = "linkedin"
    CV_FILE = "cv_file"


class ExpectedField(BaseModel):
    """One field the form is expected to ask for.

    Attributes:
        label: The field's name, as the form usually words it.
        kind: What it asks for.
        char_budget: The most characters its value should hold.
        confidence: Where it comes from.
        uncertain: Whether this ATS asks for it only on some forms.
        value: What Bruno would paste in it, from his confirmed CV; ``""`` when nothing is
            known (an open question before story 3.8, or no confirmed CV).
        required: Whether the form marks it required; ``None`` when anticipated.
        reference: The driver's reference of the observed control (story 6.5 builds its fill
            plan from it); never shown; ``None`` when anticipated.
        slot: The CV value that fills it, when one does; an anticipated field is filled by its
            registry label instead, an observed one by its slot alone.
        budget_observed: Whether ``char_budget`` is the form's own ``maxlength`` (story 6.4);
            ``False`` when it is the kind's default.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    kind: FieldKind
    char_budget: int = Field(gt=0)
    confidence: Confidence = Confidence.ANTICIPATED
    uncertain: bool = False
    value: str = ""
    required: bool | None = None
    reference: str | None = None
    slot: ValueSlot | None = None
    budget_observed: bool = False


OBSERVED_AT_FORMAT: Final = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")
"""``observed_at``: ISO-8601 UTC with a trailing ``Z``."""


class AtsTarget(BaseModel):
    """The form an Offer's apply URL leads to, as far as the registry can tell.

    Attributes:
        ats: The ATS type; ``unknown`` when the host matches no registry entry.
        recognised: Whether it matched one; ``False`` goes with a warning that blocks nothing.
        source: Where the list comes from.
        registry_version: The registry's :data:`REGISTRY_VERSION` when the list was built.
        fields: The fields, in the order the form asks for them.
        observed_host: The host the observed list was read on; ``None`` when anticipated.
        observed_at: When it was read, ISO-8601 UTC with a trailing ``Z``; ``None`` when
            anticipated.
        fallback: The anticipated list stands in for an observed one the store could not read
            (story 6.4); shown as one line, never silent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ats: AtsType
    recognised: bool
    source: Confidence = Confidence.ANTICIPATED
    registry_version: str = REGISTRY_VERSION
    fields: tuple[ExpectedField, ...]
    observed_host: str | None = None
    observed_at: str | None = None
    fallback: bool = False

    @model_validator(mode="after")
    def _one_source(self) -> "AtsTarget":
        """Every field comes from the target's source.

        An observed and an anticipated field never share one list (AD-7).
        """
        if any(field.confidence is not self.source for field in self.fields):
            raise ValueError("every field's confidence must be the target's source")
        if self.source is Confidence.OBSERVED:
            if not self.observed_host or not OBSERVED_AT_FORMAT.match(self.observed_at or ""):
                raise ValueError("an observed list names its host and an ISO observed_at")
            if self.fallback:
                raise ValueError("only an anticipated list stands in as a fallback")
        elif self.observed_host is not None or self.observed_at is not None:
            raise ValueError("an anticipated list has no observed host or time")
        return self


@dataclass(frozen=True)
class _Spec:
    label: str
    kind: FieldKind
    budget: int
    slot: ValueSlot | None = None


FIRST_NAME: Final = _Spec("First name", FieldKind.IDENTITY, NAME_BUDGET, ValueSlot.FIRST_NAME)
LAST_NAME: Final = _Spec("Last name", FieldKind.IDENTITY, NAME_BUDGET, ValueSlot.LAST_NAME)
FULL_NAME: Final = _Spec("Full name", FieldKind.IDENTITY, NAME_BUDGET, ValueSlot.FULL_NAME)
EMAIL: Final = _Spec("Email", FieldKind.CONTACT, CONTACT_BUDGET, ValueSlot.EMAIL)
PHONE: Final = _Spec("Phone", FieldKind.CONTACT, CONTACT_BUDGET, ValueSlot.PHONE)
CV: Final = _Spec("CV", FieldKind.FILE, FILE_BUDGET, ValueSlot.CV_FILE)
RESUME: Final = _Spec("Resume/CV", FieldKind.FILE, FILE_BUDGET, ValueSlot.CV_FILE)
LINKEDIN: Final = _Spec("LinkedIn", FieldKind.LINK, LINK_BUDGET, ValueSlot.LINKEDIN)
LINKEDIN_PROFILE: Final = _Spec("LinkedIn profile", FieldKind.LINK, LINK_BUDGET, ValueSlot.LINKEDIN)
WEBSITE: Final = _Spec("Website", FieldKind.LINK, LINK_BUDGET)
GITHUB: Final = _Spec("GitHub URL", FieldKind.LINK, LINK_BUDGET)
COVER_LETTER: Final = _Spec("Cover letter", FieldKind.OPEN_QUESTION, LONG_ANSWER_BUDGET)
MOTIVATION: Final = _Spec("Cover letter / motivation", FieldKind.OPEN_QUESTION, LONG_ANSWER_BUDGET)
WHY_THIS_ROLE: Final = _Spec("Why this role", FieldKind.OPEN_QUESTION, SHORT_ANSWER_BUDGET)
WHY_THIS_COMPANY: Final = _Spec(
    "Why do you want to work here?", FieldKind.OPEN_QUESTION, SHORT_ANSWER_BUDGET
)
ADDITIONAL_INFORMATION: Final = _Spec(
    "Additional information", FieldKind.OPEN_QUESTION, LONG_ANSWER_BUDGET
)
MESSAGE_TO_HIRING_TEAM: Final = _Spec(
    "Message to the hiring team", FieldKind.OPEN_QUESTION, LONG_ANSWER_BUDGET
)
HEARD_ABOUT_US: Final = _Spec("How did you hear about us?", FieldKind.CHOICE, CHOICE_BUDGET)
WORK_AUTHORISATION: Final = _Spec(
    "Are you legally authorised to work in this country?", FieldKind.CHOICE, CHOICE_BUDGET
)
SPONSORSHIP: Final = _Spec("Will you require visa sponsorship?", FieldKind.CHOICE, CHOICE_BUDGET)

type _Entry = tuple[_Spec, bool]
"""A registry field and whether it is ``uncertain``."""

_SURE: Final = False
_MAYBE: Final = True

REGISTRY: Final[Mapping[AtsType, tuple[_Entry, ...]]] = {
    AtsType.GREENHOUSE: (
        (FIRST_NAME, _SURE),
        (LAST_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _SURE),
        (RESUME, _SURE),
        (COVER_LETTER, _MAYBE),
        (LINKEDIN_PROFILE, _MAYBE),
        (WEBSITE, _MAYBE),
        (WHY_THIS_COMPANY, _MAYBE),
        (HEARD_ABOUT_US, _MAYBE),
    ),
    AtsType.LEVER: (
        (RESUME, _SURE),
        (FULL_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _SURE),
        (LINKEDIN, _MAYBE),
        (GITHUB, _MAYBE),
        (WEBSITE, _MAYBE),
        (ADDITIONAL_INFORMATION, _SURE),
    ),
    AtsType.WORKDAY: (
        (FIRST_NAME, _SURE),
        (LAST_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _SURE),
        (HEARD_ABOUT_US, _SURE),
        (RESUME, _SURE),
        (LINKEDIN, _MAYBE),
        (WEBSITE, _MAYBE),
        (WORK_AUTHORISATION, _MAYBE),
        (SPONSORSHIP, _MAYBE),
    ),
    AtsType.SMARTRECRUITERS: (
        (FIRST_NAME, _SURE),
        (LAST_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _SURE),
        (RESUME, _SURE),
        (LINKEDIN_PROFILE, _MAYBE),
        (WEBSITE, _MAYBE),
        (MESSAGE_TO_HIRING_TEAM, _MAYBE),
    ),
    AtsType.ASHBY: (
        (FULL_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _MAYBE),
        (RESUME, _SURE),
        (LINKEDIN_PROFILE, _MAYBE),
        (WEBSITE, _MAYBE),
        (WHY_THIS_COMPANY, _MAYBE),
    ),
    AtsType.PERSONIO: (
        (FIRST_NAME, _SURE),
        (LAST_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _MAYBE),
        (CV, _SURE),
        (COVER_LETTER, _MAYBE),
        (LINKEDIN, _MAYBE),
        (HEARD_ABOUT_US, _MAYBE),
    ),
    AtsType.JOIN: (
        (FIRST_NAME, _SURE),
        (LAST_NAME, _SURE),
        (EMAIL, _SURE),
        (PHONE, _SURE),
        (CV, _SURE),
        (COVER_LETTER, _MAYBE),
        (LINKEDIN, _MAYBE),
    ),
}
"""Each known ATS's fields, in the order its form usually asks for them."""

GENERIC: Final[tuple[_Entry, ...]] = (
    (FIRST_NAME, _MAYBE),
    (LAST_NAME, _MAYBE),
    (EMAIL, _MAYBE),
    (PHONE, _MAYBE),
    (CV, _MAYBE),
    (LINKEDIN, _MAYBE),
    (MOTIVATION, _MAYBE),
    (WHY_THIS_ROLE, _MAYBE),
)
"""The list of an unrecognised host: what most forms ask, every field uncertain."""

DOMAINS: Final[Mapping[str, AtsType]] = {
    "greenhouse.io": AtsType.GREENHOUSE,
    "lever.co": AtsType.LEVER,
    "myworkdayjobs.com": AtsType.WORKDAY,
    "myworkdaysite.com": AtsType.WORKDAY,
    "smartrecruiters.com": AtsType.SMARTRECRUITERS,
    "ashbyhq.com": AtsType.ASHBY,
    "join.com": AtsType.JOIN,
}
"""Registrable domains matched with their subdomains (``host == d or host.endswith("." + d)``)."""
PERSONIO_SUFFIXES: Final = (".jobs.personio.de", ".jobs.personio.com")
"""Personio career sites: ``<company>.jobs.personio.de`` or ``.com``; a subdomain is required."""

_SLOTS: Final[Mapping[str, ValueSlot]] = {
    spec.label: spec.slot
    for entries in (*REGISTRY.values(), GENERIC)
    for spec, _ in entries
    if spec.slot is not None
}
"""Which CV value fills a field, by label."""


def is_cv_file(field: ExpectedField) -> bool:
    """Whether ``field`` takes the CV file.

    An observed file field takes it only with the CV slot (a cover-letter upload does not, story
    6.4); the file field of an anticipated list always does.
    """
    if field.kind is not FieldKind.FILE:
        return False
    if field.slot is not None:
        return field.slot is ValueSlot.CV_FILE
    return field.confidence is Confidence.ANTICIPATED


def ats_of(host: str) -> AtsType:
    """The ATS a host belongs to, or ``unknown``."""
    for domain, ats in DOMAINS.items():
        if is_on(host, domain):
            return ats
    if host.endswith(PERSONIO_SUFFIXES):
        return AtsType.PERSONIO
    return AtsType.UNKNOWN


def _fields(entries: tuple[_Entry, ...]) -> tuple[ExpectedField, ...]:
    return tuple(
        ExpectedField(label=spec.label, kind=spec.kind, char_budget=spec.budget, uncertain=maybe)
        for spec, maybe in entries
    )


def anticipate(url: str | None) -> AtsTarget:
    """The field list the form behind ``url`` is expected to ask for.

    ``url`` is parsed as a string, never fetched. An absent or unparsable URL (a user part, an
    unclosed bracket, no host) is an unknown host; nothing is raised.
    """
    host = host_of(url.strip()) if url else None
    ats = ats_of(host) if host else AtsType.UNKNOWN
    if ats is AtsType.UNKNOWN:
        return AtsTarget(ats=ats, recognised=False, fields=_fields(GENERIC))
    return AtsTarget(ats=ats, recognised=True, fields=_fields(REGISTRY[ats]))


def split_name(name: str) -> tuple[str, str]:
    """``name`` as first and last name.

    ``Last, First`` splits at the comma; a word all in capitals (``EXAMPLE Alex``) is the last
    name wherever it stands, unless every word is; otherwise the split is at the last space.
    One word is a first name.
    """
    written = one_line(name)
    surname, comma, given = written.partition(SURNAME_FIRST_SEPARATOR)
    if comma and surname.strip() and given.strip():
        return one_line(given), one_line(surname)
    words = written.replace(SURNAME_FIRST_SEPARATOR, NAME_SEPARATOR).split()
    capitals = [word for word in words if _is_capitalised_surname(word)]
    if capitals and len(capitals) < len(words):
        given_words = [word for word in words if not _is_capitalised_surname(word)]
        return NAME_SEPARATOR.join(given_words), NAME_SEPARATOR.join(capitals)
    first, _, last = NAME_SEPARATOR.join(words).rpartition(NAME_SEPARATOR)
    return (first, last) if first else (last, "")


def _is_capitalised_surname(word: str) -> bool:
    """Whether ``word`` is written all in capitals, as a surname often is (``EXAMPLE``)."""
    letters = [char for char in word if char.isalpha()]
    return len(letters) >= MIN_SURNAME_LETTERS and all(char.isupper() for char in letters)


def _slot_of(field: ExpectedField) -> ValueSlot | None:
    """The slot that fills ``field``: an observed field's own, never guessed from its label."""
    if field.confidence is Confidence.OBSERVED:
        return field.slot
    return field.slot or _SLOTS.get(field.label)


def with_values(target: AtsTarget, header: CvHeader, cv_host_path: str) -> AtsTarget:
    """``target`` with each field's value from the confirmed CV ``header`` and the CV's path.

    An observed field is filled by its ``slot`` alone; an anticipated one by its registry
    label. A field no CV value fills (an open question, a choice, a fact,
    a website) keeps its value.
    """
    first, last = split_name(header.name)
    values = {
        ValueSlot.FIRST_NAME: first,
        ValueSlot.LAST_NAME: last,
        ValueSlot.FULL_NAME: one_line(header.name),
        ValueSlot.EMAIL: first_email(header.contacts),
        ValueSlot.PHONE: first_phone(header.contacts),
        ValueSlot.LINKEDIN: linkedin_link(header.contacts),
        ValueSlot.CV_FILE: no_line_breaks(cv_host_path),
    }
    filled = tuple(
        field
        if (slot := _slot_of(field)) is None
        else field.model_copy(update={"value": values[slot]})
        for field in target.fields
    )
    return target.model_copy(update={"fields": filled})
