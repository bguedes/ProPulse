"""The Offer entity, shared by every way an Offer enters ProPulse (stories 2.3 and 2.10).

A :class:`RawOffer` is what a source yields; the store turns it into an :class:`Offer` by giving
it an id, a monotonic ``display_no`` and a fingerprint. :class:`OfferDTO` is what the API
answers: the Offer plus the server-computed fields; the scoring fields are omitted until the
Scorer sets them, ``is_aging``, ``age_label``, ``is_dream`` and ``insufficient_text`` (quick fix
QF-2) are always present. ``paused``
(a :class:`Paused`) is sent only for an unscored Offer the Scorer has set aside.
:func:`propulse.domain.scoring.describe` builds it. ``field_list`` (story 3.3) is the form the
apply URL is expected to lead to, computed from the URL string on every read and never stored.
:data:`OfferSummary` is the list form of the DTO: the same fields without ``description``
(story 2.6), ``apply_url``, ``field_list``, ``job`` (the Offer's latest generation job,
story 3.7B) and ``answers`` (its drafted answers merged with Bruno's edits, story 3.8), which
only the detail carries.

Two pure helpers live here: :func:`fingerprint`, the secondary deduplication key, and
:func:`snippet`. URL canonicalisation is not here; the only URL the domain reads is the apply
URL's host, as a string, for the field list (:func:`propulse.domain.ats.anticipate`).
"""

import re
import unicodedata
from collections.abc import Mapping
from datetime import date
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from propulse.domain.answers import AnswerView
from propulse.domain.ats import AtsTarget, anticipate
from propulse.domain.auto_generation import AutoReview
from propulse.domain.cost import next_month_start
from propulse.domain.form_keys import FormReadability, form_readability
from propulse.domain.hashing import short_hash
from propulse.domain.jobs import OfferJob
from propulse.domain.prefill import PrefillOutcome, PrefillReadiness
from propulse.domain.scorable import text_is_insufficient

MANUAL_SOURCE: Final = "manual"
LINKEDIN_SOURCE: Final = "linkedin"
"""The source of an Offer read from a LinkedIn job-alert digest (story 2.3)."""
SNIPPET_LENGTH: Final = 280
FINGERPRINT_SEPARATOR: Final = "|"
SERVER_FIELDS: Final = (
    "score",
    "score_band",
    "rationale",
    "matched",
    "missed",
    "target_language",
    "paused",
    "apply_url",
    "auto_review",
)
"""The fields the API omits, rather than sending ``null``, until a stage or Bruno sets them."""
LIST_OMITTED: Final = frozenset(
    {
        "description",
        "apply_url",
        "field_list",
        "form_readability",
        "job",
        "answers",
        "posting_match",
        "auto_match",
        "prefill_readiness",
        "latest_prefill",
        "generation_readiness",
    }
)
"""The fields the list payload leaves out; ``GET /api/offers/{ref}`` still carries them."""
_WHITESPACE: Final = re.compile(r"\s+")

type Hydration = Literal["snippet_only", "driven", "pasted"]
type HydrationView = Literal["snippet_only", "fetched", "driven", "pasted"]
"""The hydration the API answers: the stored one, or ``fetched`` (story 8.4b), derived on every
read for a ``snippet_only`` Offer with a current proposal and never stored."""
FETCHED: Final = "fetched"
type ScoreBand = Literal["high", "mid", "low"]
type TargetLanguage = Literal["en", "fr"]
type PauseReason = Literal["cost_cap", "max_failures", "precondition"]
"""Why the Scorer parked an Offer: the monthly cost cap refused its call, it failed
``MAX_FAILURES`` times this month, or the criteria or the CV are missing."""
MAX_SCORE_FAILURES: Final = 3
"""How many scoring failures in a UTC month park an Offer."""


class RawOffer(BaseModel):
    """An Offer as a source yields it, before the store numbers it.

    Attributes:
        source: Where it came from; ``manual`` for an Offer Bruno added by hand.
        native_id: Its id at the source; the canonical apply URL for a manual Offer.
        title: The job title.
        company: The hiring company.
        location: Where the job is, when stated.
        posted_date: When the source says it was posted, when it says so.
        listing_url: The URL as the source gave it.
        snippet: A short excerpt of the text, whitespace collapsed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(min_length=1)
    native_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    location: str | None = None
    posted_date: date | None = None
    listing_url: str = Field(min_length=1)
    snippet: str


class Offer(RawOffer):
    """A stored Offer.

    Attributes:
        id: Its UUIDv7.
        display_no: The file number Bruno sees; monotonic, from 1.
        fingerprint: :func:`fingerprint` of its company, title and location.
        hydration: ``snippet_only``, ``driven`` or ``pasted`` (the full text is present).
        description: The full text, when known.
        first_seen_at: When it was first stored; UTC ISO-8601 with a trailing ``Z``.
        is_dream: Whether Bruno filed it as a dream role (story 2.6); persisted.
        apply_url: The apply URL Bruno pasted with its text (story 3.2), stored as given and
            never fetched; ``None`` until he gives one.
        is_hidden: Whether it is hidden from every list (quick fix QF-1,
            :mod:`propulse.domain.hidden`); read from its latest marker, never stored on it. The
            detail and its deep link still serve a hidden Offer, so this flag says so.
    """

    id: UUID
    display_no: int = Field(gt=0)
    fingerprint: str
    hydration: Hydration
    description: str | None = None
    first_seen_at: str
    is_dream: bool = False
    apply_url: str | None = None
    is_hidden: bool = False


class Paused(BaseModel):
    """Why the Scorer set an unscored Offer aside, and when it will try it again.

    The first sweep of the next UTC month releases every park, whatever its reason; a restart,
    a criteria change or a CV confirm releases it earlier.

    Attributes:
        reason: ``cost_cap``, ``max_failures`` or ``precondition``.
        retry_on: The first day of the UTC month after the park, for every reason.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: PauseReason
    retry_on: date

    @model_validator(mode="after")
    def _first_of_a_month(self) -> "Paused":
        if self.retry_on.day != 1:
            raise ValueError("a parked Offer is retried on the first day of a month")
        return self

    @classmethod
    def of(cls, reason: PauseReason, month: str) -> "Paused":
        """The pause of an Offer parked for ``reason`` during the UTC ``month`` (``YYYY-MM``)."""
        return cls(reason=reason, retry_on=next_month_start(month))


type ReadinessState = Literal[
    "ready",
    "scoring",
    "scoring_failed",
    "score_parked",
    "not_hydrated",
    "needs_posting",
    "hidden",
    "no_cv",
]
"""Whether ``Generate package`` may be pressed, else why not (story 9.1, AD-17)."""


class GenerationReadiness(BaseModel):
    """Whether a generation may start for an Offer, as one closed value derived on the server.

    The same rule as the server's: ``ready`` exactly when the Offer is hydrated, a CV is
    imported and its Score is current for its text
    (:func:`propulse.domain.scoring.current_score`), which ``POST /api/offers/{ref}/generate``
    also requires (``409 offer_not_scored`` otherwise). ``scoring``: the Scorer has the Offer
    queued or running; ``scoring_failed``: its last scoring failed and it is not parked (the
    next sweep tries again); ``score_parked``: the Scorer set it aside, ``reason`` saying why
    and ``retry_on`` when it tries again; ``needs_posting``: too little text to score, its
    posting or URL is needed; ``hidden``: hidden as a digest's layout line.

    Attributes:
        state: One of :data:`ReadinessState`.
        reason: Why the Score is parked; only with ``score_parked``.
        retry_on: When a parked Score is tried again; only with ``score_parked``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ReadinessState
    reason: PauseReason | None = None
    retry_on: date | None = None

    @model_validator(mode="after")
    def _reason_only_when_parked(self) -> "GenerationReadiness":
        parked = self.state == "score_parked"
        if (self.reason is not None) != parked or (self.retry_on is not None and not parked):
            raise ValueError("a reason is given exactly when the Score is parked")
        return self


class ReadinessFacts(BaseModel):
    """What the generation readiness is derived from, all of it known to the detail read.

    Attributes:
        hidden: The Offer is hidden as a digest's layout line (quick fix QF-1).
        thin: It has too little text to be scored (quick fix QF-2).
        hydrated: Its full text is stored.
        has_cv: A CV is imported.
        scored: It has a Score current for its text.
        paused: Why the Scorer set it aside, while unscored.
        failed: Its last scoring failed, and it is not parked.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    hidden: bool = False
    thin: bool = False
    hydrated: bool
    has_cv: bool
    scored: bool
    paused: Paused | None = None
    failed: bool = False


def generation_readiness(facts: ReadinessFacts) -> GenerationReadiness:
    """The readiness of an Offer's generation, in this order of precedence.

    ``hidden``, ``needs_posting``, ``not_hydrated``, ``no_cv``, then ``ready`` when scored,
    ``score_parked`` when paused, ``scoring_failed`` after a failure, else ``scoring``.
    """
    unscored: list[tuple[bool, ReadinessState]] = [
        (facts.hidden, "hidden"),
        (facts.thin, "needs_posting"),
        (not facts.hydrated, "not_hydrated"),
        (not facts.has_cv, "no_cv"),
        (facts.scored, "ready"),
    ]
    for holds, state in unscored:
        if holds:
            return GenerationReadiness(state=state)
    if facts.paused is not None:
        return GenerationReadiness(
            state="score_parked", reason=facts.paused.reason, retry_on=facts.paused.retry_on
        )
    return GenerationReadiness(state="scoring_failed" if facts.failed else "scoring")


class PostingMatch(BaseModel):
    """The posting found on the employer's site and proposed for an Offer (story 8.4b).

    Attributes:
        read_id: The id of the read Bruno sees; a confirmation or a rejection names it.
        host: The posting's host on the employer's site.
        title: The posting's title, as the employer's index gave it.
        location: Its location, or ``None`` when the index did not give it.
        rank: The candidate's rank in its resolution attempt, from 1.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_id: UUID
    host: str = Field(min_length=1)
    title: str
    location: str | None = None
    rank: int = Field(ge=1)


class AutoMatch(PostingMatch):
    """The posting confirmed automatically as a clear match (story 9.3).

    Attributes:
        url: The posting's public URL on the employer's site.
        rejectable: Whether ``Ce n'est pas elle`` is offered: not once the Application is
            marked submitted.
    """

    url: str = Field(min_length=1)
    rejectable: bool


class OfferDTO(Offer):
    """An Offer as the API answers it, with the server-computed fields.

    Attributes:
        score: The Score in ``[0, 100]``, once scored.
        score_band: ``high``, ``mid`` or ``low``, once scored.
        rationale: Why, naming matches and misses, once scored.
        matched: The criteria and skills the Offer matches, once scored.
        missed: Those it misses, once scored.
        target_language: ``en`` or ``fr``, once scored.
        paused: Why the Scorer set it aside and when it will retry; only while unscored.
        is_aging: More than 7 days since it was first seen; always sent.
        age_label: How long ago it was first seen: ``Nm``, ``Nh`` or ``Nd``; always sent.
        is_dream: Whether Bruno filed it as a dream role; always sent.
        field_list: The fields the form behind its apply URL (else its listing URL) is expected
            to ask for (story 3.3); computed on read, never stored; always sent, values empty
            until the detail read fills them from the confirmed CV. The detail read passes the
            resolver's list (story 6.4: observed when a read of the form is stored); the list
            items leave it out.
        form_readability: Whether the form behind the apply URL may be read on request, else
            the closed reason (story 6.4); computed on read from the URL string; the list items
            leave it out.
        job: The Offer's latest generation job (story 3.7B); filled by the detail read only,
            ``null`` everywhere else and without a job; the list items leave it out.
        answers: Its open questions, each drafted answer merged with Bruno's edit (story 3.8);
            filled by the detail read only, ``[]`` without an open question, ``null`` before
            any draft or edit and everywhere else; the list items leave it out.
        hydration: The stored hydration, or ``fetched`` while a found posting awaits Bruno's
            confirmation (story 8.4b).
        posting_match: That found posting; filled by the detail read only, ``null`` without
            one and everywhere else; the list items leave it out.
        auto_confirmed: The Offer's posting was confirmed automatically as a clear match
            (story 9.3) and still holds; always sent.
        auto_match: That posting, with its URL and whether it may be rejected; filled by the
            detail read only, ``null`` without one and everywhere else; the list items leave it
            out.
        insufficient_text: The Offer has no description and too little snippet text to be
            scored (quick fix QF-2, :mod:`propulse.domain.scorable`); computed on read, never
            stored; always sent. While it holds, no Score is sent, an older one included.
        prefill_readiness: Whether ``Pré-remplir le formulaire`` may run, else the closed reason
            (story 6.5); filled by the detail read only, ``null`` everywhere else; the list items
            leave it out.
        latest_prefill: The Application's latest pre-fill outcome (story 6.5); filled by the
            detail read only, ``null`` without one and everywhere else; the list items leave it
            out.
        generation_readiness: Whether ``Generate package`` may be pressed, else why not
            (story 9.1); filled by the detail read only, ``null`` everywhere else; the list
            items leave it out.
        auto_review: The morning list's tag of an Offer an automatic job generated (story 9.4):
            ``ready_to_review`` or ``generation_failed``; filled by the list read only, omitted
            otherwise.
    """

    hydration: HydrationView  # type: ignore[assignment]  # the API's wider view of the stored value

    score: int | None = Field(default=None, ge=0, le=100)
    score_band: ScoreBand | None = None
    rationale: str | None = None
    matched: tuple[str, ...] | None = None
    missed: tuple[str, ...] | None = None
    target_language: TargetLanguage | None = None
    paused: Paused | None = None
    # Required here (no default), so the generated client types them as always present.
    is_aging: bool
    age_label: str = Field(min_length=2)
    is_dream: bool
    field_list: AtsTarget
    form_readability: FormReadability
    job: OfferJob | None = None
    answers: tuple[AnswerView, ...] | None = None
    posting_match: PostingMatch | None = None
    auto_confirmed: bool = False
    auto_match: AutoMatch | None = None
    insufficient_text: bool
    prefill_readiness: PrefillReadiness | None = None
    latest_prefill: PrefillOutcome | None = None
    generation_readiness: GenerationReadiness | None = None
    auto_review: AutoReview | None = None

    @model_validator(mode="before")
    @classmethod
    def _anticipated_fields(cls, data: object) -> object:
        """Compute ``field_list`` from the URLs when it is not given (a list item omits it)."""
        if isinstance(data, Mapping) and data.get("field_list") is None:
            url = data.get("apply_url") or data.get("listing_url")
            return {**data, "field_list": anticipate(url if isinstance(url, str) else None)}
        return data

    @model_validator(mode="before")
    @classmethod
    def _readability(cls, data: object) -> object:
        """Compute ``form_readability`` from the apply URL when it is not given."""
        if isinstance(data, Mapping) and data.get("form_readability") is None:
            url = data.get("apply_url")
            return {
                **data,
                "form_readability": form_readability(url if isinstance(url, str) else None),
            }
        return data

    @model_validator(mode="before")
    @classmethod
    def _thin_text(cls, data: object) -> object:
        """Compute ``insufficient_text`` from the text fields; refuse a contradicting value.

        A list item carries no ``description``: one that says ``false`` is taken as described
        (the server computed it from the full text), so only a ``true`` is checked there.
        """
        if not isinstance(data, Mapping):
            return data
        given = data.get("insufficient_text")
        location, description = data.get("location"), data.get("description")
        if given is False and "description" not in data:
            return data
        thin = text_is_insufficient(
            title=str(data.get("title") or ""),
            company=str(data.get("company") or ""),
            location=location if isinstance(location, str) else None,
            snippet=str(data.get("snippet") or ""),
            description=description if isinstance(description, str) else None,
        )
        if given is not None and given != thin:
            raise ValueError("insufficient_text contradicts the Offer's text")
        return {**data, "insufficient_text": thin}

    @classmethod
    def of(
        cls,
        offer: Offer,
        *,
        is_aging: bool,
        age_label: str,
        scored: Mapping[str, object] | None = None,
        insufficient_text: bool | None = None,
    ) -> "OfferDTO":
        """The DTO of ``offer``, with the server-computed fields given.

        Args:
            offer: The stored Offer.
            is_aging: Whether it is aging.
            age_label: How long ago it was first seen (``Nm``, ``Nh`` or ``Nd``).
            scored: The scoring fields (names in :data:`SERVER_FIELDS`), when it was scored.
            insufficient_text: The thin-text flag, when the caller computed it (``describe``);
                computed from the Offer otherwise. A value the rule contradicts is refused.
        """
        computed: dict[str, object] = {"is_aging": is_aging, "age_label": age_label}
        if insufficient_text is not None:
            computed["insufficient_text"] = insufficient_text
        return cls.model_validate({**offer.model_dump(), **(scored or {}), **computed})

    def to_json(self) -> dict[str, Any]:
        """Serialise for the envelope; an unset server-computed field is omitted, not null."""
        unset = {name for name in SERVER_FIELDS if getattr(self, name) is None}
        return self.model_dump(mode="json", exclude=unset)

    def to_summary_json(self) -> dict[str, Any]:
        """The list form of :meth:`to_json`: without the fields in :data:`LIST_OMITTED`."""
        return {name: value for name, value in self.to_json().items() if name not in LIST_OMITTED}


_SUMMARY_FIELDS: Final[dict[str, Any]] = {
    name: (field.annotation, field)
    for name, field in OfferDTO.model_fields.items()
    if name not in LIST_OMITTED
}
OfferSummary: Final[type[BaseModel]] = create_model(
    "OfferSummary",
    __doc__=(
        "An Offer as ``GET /api/offers`` lists it: :class:`OfferDTO` without its text, its apply "
        "URL, its field list, its latest job and its answers (:data:`LIST_OMITTED`)."
    ),
    **_SUMMARY_FIELDS,
)
"""The list item's schema, derived from :class:`OfferDTO` so the two cannot drift."""


class OfferAddOutcome(BaseModel):
    """What adding an Offer did.

    Attributes:
        offer: The Offer now stored: the new one, or the existing one it duplicates.
        created: ``False`` when an Offer with the same source and native id, or the same
            fingerprint, already existed.
        hydrated: ``True`` when that existing Offer held only a snippet and took the added
            text (story 3.2); otherwise a duplicate writes nothing.
        application_created: ``True`` when this add created the Offer's Application.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer: Offer
    created: bool
    hydrated: bool = False
    application_created: bool = False


class OfferHydration(BaseModel):
    """What hydrating an Offer did (story 3.2).

    Attributes:
        offer: The Offer as now stored, its text and hydration set.
        previous: Its hydration before.
        application_created: ``True`` when this was its first hydration, which created its
            Application.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer: Offer
    previous: Hydration
    application_created: bool


def _normalise(part: str | None) -> str:
    """NFKC, casefold, drop punctuation, collapse whitespace."""
    folded = unicodedata.normalize("NFKC", part or "").casefold()
    kept = "".join(char for char in folded if not unicodedata.category(char).startswith("P"))
    return _WHITESPACE.sub(" ", kept).strip()


def fingerprint(company: str, title: str, location: str | None) -> str:
    """The content fingerprint: the secondary deduplication key.

    Args:
        company: The hiring company.
        title: The job title.
        location: The location, or ``None``.

    Returns:
        :func:`short_hash` of ``company|title|location``, each part NFKC-normalised,
        casefolded, stripped of punctuation and with its whitespace collapsed.
    """
    parts = (_normalise(company), _normalise(title), _normalise(location))
    return short_hash(FINGERPRINT_SEPARATOR.join(parts))


def snippet(text: str) -> str:
    """The first 280 characters of ``text`` once its whitespace is collapsed."""
    return _WHITESPACE.sub(" ", text).strip()[:SNIPPET_LENGTH]
