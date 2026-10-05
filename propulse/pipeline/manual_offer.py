"""Manual Offers: Bruno adds an Offer by hand, from its apply URL and its full text (story 2.10).

This is a fallback path; automatic collection is the job-alert digests of story 2.3. The Offer
takes the collected Offer's shape with source ``manual``: its native id is the canonical apply
URL, its snippet the start of the text, and its hydration ``pasted``. Title, company and
location are typed by Bruno; no model extracts them. The add's URL is never fetched.

Each add emits ``offer.created`` or ``offer.deduplicated`` with the text's hash, never the text.
A created Offer is then handed to ``on_created`` (the background Scorer's queue, story 2.4);
whatever that hook raises is emitted and never reaches the adder.

Hydration (story 3.2): :meth:`ManualOfferService.hydrate` stores pasted text, and optionally an
apply URL, against an existing Offer and sets its hydration to ``pasted``; an add whose Offer
duplicates a ``snippet_only`` one hydrates it the same way, with the add's URL as its apply
URL. The apply URL is checked with the add's rules and stored as given; it is never fetched
alongside pasted text. Each hydration emits one ``offer.hydrated`` (the text's hash, the
previous and new hydration, whether an apply URL was set, whether the Offer's Application was
created), never the text,
then hands the Offer to ``on_hydrated`` to be scored again, since its Score was made from the
snippet. Nothing is generated and no model is called.

Story 8.4c: with a URL reader wired, a hydration with blank text and an apply URL reads the
posting behind that URL (:class:`~propulse.pipeline.posting_url.PostingUrlReader`) and stores
its text with the pasted URL as ``driven``: Bruno chose the URL, which is the confirmation. Its
``offer.hydrated`` carries ``source: "careers_url"``. A refused URL or a failed read raises and
writes nothing. Without a reader, blank text stays an error; with text, nothing is fetched.

:meth:`ManualOfferService.set_dream` files any Offer, manual or collected, as a dream role or
takes it out (story 2.6); a change is recorded as ``offer.dream_changed``, by Bruno.

Quick fix QF-1: an add whose title and company are both lines of a digest's layout is refused
with :class:`~propulse.ports.errors.OfferIsDigestChrome`; one with a single such field is stored
and warned about (``offer.chrome_suspect``, naming the field, never its text). A hidden Offer
cannot be hydrated, by paste or URL, until it is unhidden: :class:`OfferHidden`.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.digest_chrome import ChromeMatch, chrome_match, is_chrome_line
from propulse.domain.hashing import short_hash
from propulse.domain.offers import (
    MANUAL_SOURCE,
    Hydration,
    Offer,
    OfferAddOutcome,
    OfferHydration,
    RawOffer,
    snippet,
)
from propulse.domain.postings import MAX_DESCRIPTION_LENGTH, PostingRead
from propulse.ports.errors import (
    OfferHidden,
    OfferInputInvalid,
    OfferIsDigestChrome,
    OfferNotFound,
)
from propulse.ports.offers import OfferRepository

MAX_URL_LENGTH: Final = 2048
MAX_FIELD_LENGTH: Final = 300
MAX_TEXT_LENGTH: Final = MAX_DESCRIPTION_LENGTH
"""A pasted posting's cap, the one a posting read from the employer's page has (8.4a)."""
SCHEMES: Final = frozenset({"http", "https"})
UTM_PREFIX: Final = "utm_"
CREATED_EVENT: Final = "offer.created"
DEDUPLICATED_EVENT: Final = "offer.deduplicated"
ENQUEUE_FAILED_EVENT: Final = "offer.enqueue_failed"
DREAM_CHANGED_EVENT: Final = "offer.dream_changed"
HYDRATED_EVENT: Final = "offer.hydrated"
CHROME_SUSPECT_EVENT: Final = "offer.chrome_suspect"
PASTED: Final[Hydration] = "pasted"
DRIVEN: Final[Hydration] = "driven"
CAREERS_URL_SOURCE: Final = "careers_url"
URL_FIELD: Final = "url"
APPLY_URL_FIELD: Final = "apply_url"
_SCHEME_SEPARATOR: Final = "://"
_NOT_FOUND: Final = "no Offer has this id or number: list them with `offer list`"


def _invalid_url(reason: str, field: str = URL_FIELD) -> OfferInputInvalid:
    return OfferInputInvalid(field, reason)


def canonical_url(url: str, *, field: str = URL_FIELD) -> str:
    """The canonical form of an apply URL: the native id of a manual Offer.

    The scheme and host are lowercased; the fragment, every ``utm_*`` query parameter and a
    trailing ``/`` of the path are removed. Everything else is kept as given. A URL carrying
    credentials (``user@`` in its authority) is refused, so none is ever stored or printed.

    Args:
        url: An absolute ``http`` or ``https`` URL.
        field: The field an error names: ``url``, or ``apply_url`` for a hydration.

    Returns:
        The canonical URL.

    Raises:
        OfferInputInvalid: ``url`` is not an absolute ``http``/``https`` URL with a host,
            holds whitespace or control characters, or carries credentials.
    """
    if any(char.isspace() or not char.isprintable() for char in url):
        raise _invalid_url("must not contain whitespace or control characters", field)
    scheme, separator, rest = url.partition(_SCHEME_SEPARATOR)
    scheme = scheme.lower()
    if not separator or scheme not in SCHEMES:
        raise _invalid_url("must be an absolute http or https URL", field)
    rest = rest.split("#", 1)[0]
    cut = min((index for index in (rest.find("/"), rest.find("?")) if index >= 0), default=None)
    authority, tail = (rest, "") if cut is None else (rest[:cut], rest[cut:])
    if "@" in authority:
        raise _invalid_url("must not contain credentials", field)
    host = authority
    if not _host_name(host):
        raise _invalid_url("must name a host", field)
    path, _, query = tail.partition("?")
    kept = [
        param
        for param in query.split("&")
        if param and not param.split("=", 1)[0].lower().startswith(UTM_PREFIX)
    ]
    path = path.removesuffix("/")
    suffix = f"?{'&'.join(kept)}" if kept else ""
    return f"{scheme}{_SCHEME_SEPARATOR}{host.lower()}{path}{suffix}"


def _host_name(authority: str) -> str:
    """The host of ``authority`` without its port; an IPv6 literal is kept whole."""
    if authority.startswith("["):
        return authority
    return authority.split(":", 1)[0]


def _required(field: str, value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise OfferInputInvalid(field, "is required")
    if len(stripped) > MAX_FIELD_LENGTH:
        raise OfferInputInvalid(field, f"must be at most {MAX_FIELD_LENGTH} characters")
    return stripped


def _optional(field: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    return _required(field, value)


def _check_text(text: str) -> None:
    if not text.strip():
        raise OfferInputInvalid("text", "must not be blank")
    if len(text) > MAX_TEXT_LENGTH:
        raise OfferInputInvalid("text", f"must be 1 to {MAX_TEXT_LENGTH} characters")


def _check_url(url: str, field: str = URL_FIELD) -> None:
    if len(url) > MAX_URL_LENGTH:
        raise _invalid_url(f"must be at most {MAX_URL_LENGTH} characters", field)


def _check_apply_url(apply_url: str | None) -> str | None:
    """The apply URL as given, its ends trimmed, once checked with the add's rules.

    ``None`` when absent or blank. Its canonical form is computed only to check it; it is
    neither stored nor fetched.
    """
    trimmed = (apply_url or "").strip()
    if not trimmed:
        return None
    _check_url(trimmed, APPLY_URL_FIELD)
    canonical_url(trimmed, field=APPLY_URL_FIELD)
    return trimmed


def _unchanged(offer: Offer, text: str, apply_url: str | None) -> bool:
    """Whether a paste of ``text`` and ``apply_url`` would leave the pasted ``offer`` as it is."""
    return (
        offer.hydration == PASTED
        and offer.description is not None
        and short_hash(offer.description) == short_hash(text)
        and (apply_url is None or apply_url == offer.apply_url)
    )


def _ignore(offer: Offer) -> None:
    return None


def _warn_chrome(offer: Offer, field: str) -> None:
    """Warn that one of a manual Offer's two fields reads like a digest's layout (QF-1)."""
    observability.emit(
        CHROME_SUSPECT_EVENT,
        component=Component.API,
        level="warning",
        actor="bruno",
        offer_id=offer.id,
        status="suspect",
        payload={"display_no": offer.display_no, "field": field},
    )


def _ignore_url(offer: Offer, url: str) -> None:
    return None


type UrlReader = Callable[[UUID, str], PostingRead]
"""Reads the posting behind a pasted apply URL for an Offer; raises when it may not or fails."""


class ManualOfferService:
    """Adds manual Offers, and reads Offers back."""

    def __init__(
        self,
        repository: OfferRepository,
        *,
        on_created: Callable[[Offer], None] = _ignore,
        on_hydrated: Callable[[Offer], None] = _ignore,
        read_url: UrlReader | None = None,
        on_url_read: Callable[[Offer, str], object] = _ignore_url,
    ) -> None:
        """Wire the service to the Offer store.

        Args:
            repository: The Offer store.
            on_created: Called with each newly created Offer, after it is stored.
            on_hydrated: Called with each Offer hydrated, after it is stored, to score it again.
            read_url: Reads the posting behind a pasted apply URL (story 8.4c); without it, a
                hydration needs its text.
            on_url_read: Called with an Offer hydrated from a pasted URL's read and that URL,
                after it is stored (story 8.6b: a public board URL proposes its board).
        """
        self._repository = repository
        self._on_created = on_created
        self._on_hydrated = on_hydrated
        self._read_url = read_url
        self._on_url_read = on_url_read

    def add(
        self, *, url: str, title: str, company: str, location: str | None, text: str
    ) -> OfferAddOutcome:
        """Validate and store a manual Offer, or return the one it duplicates.

        Args:
            url: The apply URL, as Bruno gave it; at most 2048 characters.
            title: The job title; required, at most 300 characters.
            company: The hiring company; required, at most 300 characters.
            location: The location, or ``None``; at most 300 characters.
            text: The Offer's full text; 1 to 100 000 characters.

        Returns:
            The Offer now stored, whether it was created, and whether an existing
            ``snippet_only`` Offer took the text (``hydrated``).

        Raises:
            OfferInputInvalid: A field is missing, malformed or too long; nothing was stored.
            OfferIsDigestChrome: The title and the company are both digest chrome; nothing was
                stored.
            StoreError: The Offer could not be written.
        """
        _check_url(url)
        native_id = canonical_url(url)
        checked_title = _required("title", title)
        checked_company = _required("company", company)
        checked_location = _optional("location", location)
        _check_text(text)
        match = chrome_match(checked_title, checked_company)
        if match is ChromeMatch.FULL:
            raise OfferIsDigestChrome
        raw = RawOffer(
            source=MANUAL_SOURCE,
            native_id=native_id,
            title=checked_title,
            company=checked_company,
            location=checked_location,
            posted_date=None,
            listing_url=url,
            snippet=snippet(text),
        )
        outcome = self._repository.add(raw, hydration=PASTED, description=text, apply_url=url)
        if outcome.hydrated:
            self._record_hydration(
                outcome.offer,
                text,
                previous="snippet_only",
                apply_url_set=True,
                application_created=outcome.application_created,
            )
            self._hand_over(outcome.offer, self._on_hydrated)
            return outcome
        observability.emit(
            CREATED_EVENT if outcome.created else DEDUPLICATED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=outcome.offer.id,
            input_hash=short_hash(text),
            status="created" if outcome.created else "deduplicated",
            payload={"display_no": outcome.offer.display_no, "source": MANUAL_SOURCE},
        )
        if match is ChromeMatch.PARTIAL:
            _warn_chrome(outcome.offer, "title" if is_chrome_line(checked_title) else "company")
        if outcome.created:
            self._hand_over(outcome.offer, self._on_created)
        return outcome

    def hydrate(
        self, ref: UUID | int, *, text: str | None, apply_url: str | None
    ) -> OfferHydration:
        """Store pasted ``text``, and ``apply_url`` when given, against the Offer ``ref``.

        Its hydration becomes ``pasted``: a ``snippet_only`` Offer takes its full text, a
        hydrated one has its text replaced (its apply URL too, when one is given). The first
        hydration creates the Offer's ``identified`` Application. The Offer is then handed to be
        scored again. Nothing is generated, fetched or sent to a model. Pasting the text a
        ``pasted`` Offer already holds, with no new apply URL, is a no-op: nothing is written,
        audited or queued, and the Offer is answered as it is.

        With blank or absent ``text``, an apply URL and a URL reader wired, the posting is read
        from that URL instead and stored as ``driven`` (story 8.4c).

        Args:
            ref: The Offer's id or number.
            text: Its full text; 1 to 100 000 characters, not blank; blank or ``None`` only
                with an apply URL ProPulse can read.
            apply_url: The apply URL as given, or ``None``; blank reads as ``None``.

        Returns:
            The Offer as now stored, its previous hydration, and whether its Application was
            created.

        Raises:
            OfferInputInvalid: The text or the apply URL is not valid; nothing was stored.
            OfferHidden: The Offer is hidden; nothing was stored.
            OfferNotFound: No Offer matches.
            ApplyUrlNotReadable: The text is blank and ProPulse may not read the URL's host.
            PostingUnreadable: The text is blank and the URL's posting did not read.
            StoreError: The store could not be read or written.
        """
        given = text or ""
        if not given.strip() and self._read_url is not None and (apply_url or "").strip():
            return self._hydrate_from_url(ref, apply_url or "")
        _check_text(given)
        checked_url = _check_apply_url(apply_url)
        found = self._visible(ref)
        if _unchanged(found, given, checked_url):
            return OfferHydration(offer=found, previous=found.hydration, application_created=False)
        outcome = self._repository.hydrate(
            found.id, description=given, apply_url=checked_url, hydration=PASTED
        )
        if outcome is None:  # removed between the two calls; Offers are never deleted today
            raise OfferNotFound(_NOT_FOUND)
        self._record_hydration(
            outcome.offer,
            given,
            previous=outcome.previous,
            apply_url_set=checked_url is not None,
            application_created=outcome.application_created,
        )
        self._hand_over(outcome.offer, self._on_hydrated)
        return outcome

    def _hydrate_from_url(self, ref: UUID | int, apply_url: str) -> OfferHydration:
        """Read the posting behind ``apply_url`` and store it against the Offer as ``driven``.

        Nothing is written when the URL is refused or its read fails.
        """
        checked_url = _check_apply_url(apply_url)
        if checked_url is None or self._read_url is None:  # the caller checked both
            raise OfferInputInvalid("text", "must not be blank")
        found = self._visible(ref)
        read = self._read_url(found.id, checked_url)
        outcome = self.hydrate_read(found.id, read, checked_url)
        self._after_url_read(outcome.offer, checked_url)
        return outcome

    def _after_url_read(self, offer: Offer, url: str) -> None:
        """Hand the read Offer and its URL over (story 8.6b); a failure is emitted."""
        try:
            self._on_url_read(offer, url)
        except Exception as err:  # the Offer is stored: the paster must not see this
            observability.emit(
                ENQUEUE_FAILED_EVENT,
                component=Component.API,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )

    def hydrate_read(self, ref: UUID | int, read: PostingRead, apply_url: str) -> OfferHydration:
        """Store a posting read for the Offer ``ref`` as ``driven``: Bruno chose it.

        The 8.4c path's second half, shared with a proposal accepted from an Offer's Brief
        (story 8.6a): the read's text, and ``apply_url``. The Offer is then handed over to be
        scored again.

        Raises:
            OfferInputInvalid: ``read`` holds no text; nothing was stored.
            OfferNotFound: No Offer matches.
            StoreError: The store could not be read or written.
        """
        description = read.description or ""
        if not description.strip():
            raise OfferInputInvalid("text", "must not be blank")
        found = self._visible(ref)
        outcome = self._repository.hydrate(
            found.id, description=description, apply_url=apply_url, hydration=DRIVEN
        )
        if outcome is None:  # removed between the two calls; Offers are never deleted today
            raise OfferNotFound(_NOT_FOUND)
        self._record_hydration(
            outcome.offer,
            description,
            previous=outcome.previous,
            apply_url_set=True,
            application_created=outcome.application_created,
            source=CAREERS_URL_SOURCE,
        )
        self._hand_over(outcome.offer, self._on_hydrated)
        return outcome

    @staticmethod
    def _record_hydration(  # noqa: PLR0913 - one audit entry's fields
        offer: Offer,
        text: str,
        *,
        previous: Hydration,
        apply_url_set: bool,
        application_created: bool,
        source: str | None = None,
    ) -> None:
        observability.emit(
            HYDRATED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            input_hash=short_hash(text),
            status="hydrated",
            payload={
                "display_no": offer.display_no,
                "previous_hydration": previous,
                "hydration": offer.hydration,
                "apply_url_set": apply_url_set,
                "application_created": application_created,
                **({"source": source} if source is not None else {}),
            },
        )

    @staticmethod
    def _hand_over(offer: Offer, hook: Callable[[Offer], None]) -> None:
        try:
            hook(offer)
        except Exception as err:  # the Offer is stored: the adder must not see this
            observability.emit(
                ENQUEUE_FAILED_EVENT,
                component=Component.API,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )

    def get(self, ref: UUID | int) -> Offer:
        """The Offer with id ``ref``, or numbered ``ref``.

        Raises:
            OfferNotFound: No Offer matches.
            StoreError: The store could not be read.
        """
        found = (
            self._repository.get(ref)
            if isinstance(ref, UUID)
            else self._repository.get_by_display_no(ref)
        )
        if found is None:
            raise OfferNotFound(_NOT_FOUND)
        return found

    def _visible(self, ref: UUID | int) -> Offer:
        """:meth:`get`, refused while the Offer is hidden.

        Raises:
            OfferHidden: The Offer is hidden as digest chrome (quick fix QF-1).
            OfferNotFound: No Offer matches.
            StoreError: The store could not be read.
        """
        found = self.get(ref)
        if found.is_hidden:
            raise OfferHidden(found.display_no)
        return found

    def list(self) -> list[Offer]:
        """Every Offer not hidden, newest ``display_no`` first.

        Raises:
            StoreError: The store could not be read.
        """
        return self._repository.list()

    def set_dream(self, ref: UUID | int, is_dream: bool) -> Offer:
        """File the Offer with id or number ``ref`` as a dream role, or take it out.

        ``offer.dream_changed`` is recorded, by Bruno, only when the flag actually changed.

        Returns:
            The Offer as now stored.

        Raises:
            OfferNotFound: No Offer matches.
            StoreError: The store could not be read or written.
        """
        found = self.get(ref)
        outcome = self._repository.set_dream(found.id, is_dream)
        if outcome is None:  # removed between the two calls; Offers are never deleted today
            raise OfferNotFound(_NOT_FOUND)
        offer, changed = outcome
        if changed:
            observability.emit(
                DREAM_CHANGED_EVENT,
                component=Component.API,
                actor="bruno",
                offer_id=offer.id,
                status="updated",
                payload={"display_no": offer.display_no, "is_dream": offer.is_dream},
            )
        return offer
