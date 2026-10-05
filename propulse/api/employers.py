"""The registry proposals' endpoints, behind the first-run gate (story 8.6a, ADR-0010 amended).

- ``GET /api/employers/proposals`` answers :class:`RegistryProposalsDTO`: the pending proposals
  (one per undeclared company: its public board and a link to it, the posting it matched, and
  every offer it matched), the entries accepted in the app with the offers they declare, and
  the accepted entries a file entry shadows. It fetches nothing.
- ``POST /api/employers/proposals/{id}/accept`` declares the proposed entry and queues that
  employer's offers for resolution at once; ``data`` is :class:`AcceptedDTO`. Its body is
  ``{}`` from the morning list, which confirms no match, or ``{"offer": n}`` from the Brief of
  Offer number ``n``, which also reads that offer's matched posting and stores it as ``driven``
  (decision 3 = A); ``confirmed`` says whether it was.
- ``POST /api/employers/proposals/{id}/reject`` sets the proposed board aside for good ("Ce
  n'est pas elle");
- ``POST /api/employers/proposals/{id}/reject-match`` with ``{"offer": n}`` sets aside the
  posting the proposal matched for Offer ``n`` only ("Ce n'est pas cette annonce"); the board
  stays proposable;
- ``POST /api/employers/proposals/{id}/exclude`` never searches the proposal's company again
  ("Ne plus chercher cette entreprise");
- ``POST /api/employers/entries/{id}/revoke`` ends an accepted entry ("Ne plus lire");
- ``POST /api/employers/url-proposal/preview`` with ``{"offer": n, "url": U}`` (story 8.6b;
  a POST, so the URL stays out of access logs) answers :class:`UrlProposalDTO`: the entry an
  apply URL pasted for Offer ``n`` proposes, derived from the URL alone and the Offer's company
  (``workday`` with host, tenant and site, or ``generic`` with the host), and the decision
  declaring it would reverse (``reverses``: ``excluded`` or ``revoked``). It writes and fetches
  nothing, and nothing is sent to that host;
- ``POST /api/employers/url-proposal/accept`` with ``{"offer": n, "url": U}`` ("Déclarer et
  lire") declares that entry (provenance ``url``), reads the pasted posting at once and stores
  it as ``driven``; ``data`` is :class:`UrlAcceptedDTO`: ``confirmed`` says whether it was read,
  ``sitemaps`` how many ``Sitemap:`` lines its host's ``robots.txt`` gave (``null`` when it was
  not read, ``sitemaps_unknown``), ``degraded`` and ``cause`` whether and why the entry's
  sitemap source is degraded (``no_sitemap_in_robots``, ``robots_unavailable``,
  ``robots_crawl_delay_too_long``).

A decision is committed first; the proposals as now shown are then built for the answer
(``state``), and are ``null`` when that read fails: the decision stands and the client reads
them again. Every state-changing route requires ``X-ProPulse-Client: app`` or ``cli`` and a
same-origin request (:mod:`propulse.api.guard`). Errors use the ``{ok, data, error, meta}``
envelope: ``invalid_input`` (422, a malformed request or an Offer outside the proposal's
evidence), ``offer_not_found`` (404), ``proposal_not_pending``, ``employer_already_declared``
and ``entry_not_active`` (409), ``entry_on_a_job_board`` and ``url_not_proposable`` (422, a
pasted URL on LinkedIn or a job board, named, or on no public host), ``store_unavailable`` (500)
and, for anything unexpected, ``employers_failed`` (500) with no message leaked. The work is
done by a :class:`RegistryProposalService` the composition root injects, so this ring never
imports an adapter.
"""

from collections.abc import Callable
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    INVALID_INPUT,
    STORE_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.domain.registry_proposals import MatchedPosting
from propulse.pipeline.registry_proposals import Acceptance, AppEntryView, RegistryState
from propulse.pipeline.url_proposals import UrlAcceptance, UrlProposalView
from propulse.ports.errors import (
    EmployerAlreadyDeclared,
    EntryNotActive,
    EntryRefusedJobBoard,
    OfferNotFound,
    OfferNotInEvidence,
    ProposalNotPending,
    StoreError,
    UrlNotProposable,
)

PROPOSALS_PATH: Final = "/api/employers/proposals"
ACCEPT_PATH: Final = "/api/employers/proposals/{proposal_id}/accept"
REJECT_PATH: Final = "/api/employers/proposals/{proposal_id}/reject"
REJECT_MATCH_PATH: Final = "/api/employers/proposals/{proposal_id}/reject-match"
EXCLUDE_PATH: Final = "/api/employers/proposals/{proposal_id}/exclude"
REVOKE_PATH: Final = "/api/employers/entries/{entry_id}/revoke"
URL_PROPOSAL_PATH: Final = "/api/employers/url-proposal/preview"
URL_ACCEPT_PATH: Final = "/api/employers/url-proposal/accept"
MAX_URL_BODY_BYTES: Final = 5_000
URL_BODY_MESSAGE: Final = 'the body must be exactly {"offer": <Offer number>, "url": "<apply URL>"}'
MAX_URL_LENGTH: Final = 2048
MAX_OFFER_NUMBER: Final = 2**63 - 1
URL_NOT_PROPOSABLE: Final = "url_not_proposable"
CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
MAX_BODY_BYTES: Final = 1_000
BAD_ID: Final = "must be a UUID"
BODY_MESSAGE: Final = 'the body must be {} or exactly {"offer": <Offer number>}'
OFFER_BODY_MESSAGE: Final = 'the body must be exactly {"offer": <Offer number>}'
PROPOSAL_NOT_PENDING: Final = "proposal_not_pending"
EMPLOYER_ALREADY_DECLARED: Final = "employer_already_declared"
ENTRY_ON_A_JOB_BOARD: Final = "entry_on_a_job_board"
ENTRY_NOT_ACTIVE: Final = "entry_not_active"
OFFER_NOT_FOUND: Final = "offer_not_found"
STATE_FAILED: Final = "employers_state_failed"
FAILED_MESSAGE: Final = "the registry proposal could not be handled: check the app's output"

type BoardKind = Literal[
    "greenhouse", "lever", "ashby", "phenom", "workday", "successfactors", "generic"
]


class MatchedPostingDTO(BaseModel):
    """One digest offer and the board posting it matched."""

    offer_id: UUID
    title: str
    location: str | None
    url: str
    similarity: int


class ProposalDTO(BaseModel):
    """One pending proposal: the company, its board, a link to it, and what the board listed."""

    id: UUID
    employer: str
    kind: BoardKind
    board: str
    board_url: str | None
    match: MatchedPostingDTO
    matches: list[MatchedPostingDTO]
    proposed_at: str
    provenance: Literal["probe", "url"]


class AppEntryDTO(BaseModel):
    """One entry declared in the app, and the stored offers whose company it declares."""

    id: UUID
    employer: str
    kind: BoardKind
    board: str | None
    host: str | None
    provenance: Literal["probe", "url"]
    accepted_at: str
    offer_ids: list[UUID]


class RegistryProposalsDTO(BaseModel):
    """The pending proposals, the entries accepted in the app, and those a file entry shadows."""

    proposals: list[ProposalDTO]
    accepted: list[AppEntryDTO]
    shadowed: list[AppEntryDTO]


class UrlProposalDTO(BaseModel):
    """The entry a pasted apply URL proposes: nothing was sent to its host (story 8.6b)."""

    url: str
    employer: str
    kind: BoardKind
    host: str
    tenant: str | None
    site: str | None
    board: str | None
    reads_now: bool
    reverses: Literal["excluded", "revoked"] | None


class UrlAcceptedDTO(BaseModel):
    """What a URL acceptance did, and the proposals as now shown.

    Attributes:
        entry_id: The ``accepted`` row, the id "Ne plus lire" revokes.
        queued: How many of that employer's offers were queued for resolution at once.
        confirmed: Whether the pasted posting was read and stored as ``driven``.
        sitemaps: How many ``Sitemap:`` lines its host's ``robots.txt`` gave on that host;
            ``null`` when it was not read.
        sitemaps_unknown: The posting was read, but its host's ``robots.txt`` was not.
        degraded: Whether the entry's sitemap source is ``degraded``: shown on the morning
            list, the paste still offered.
        cause: Why it is degraded.
        reverses: The decision the acceptance reversed (``excluded``, ``revoked``), if any.
        state: The proposals as now shown; ``null`` when they could not be read.
    """

    entry_id: UUID
    queued: int
    confirmed: bool
    sitemaps: int | None
    sitemaps_unknown: bool
    degraded: bool
    cause: str | None
    reverses: Literal["excluded", "revoked"] | None
    state: RegistryProposalsDTO | None


class UrlBody(BaseModel):
    """The body of a URL acceptance: the Offer number and the URL pasted for it."""

    model_config = ConfigDict(extra="forbid")

    offer: StrictInt = Field(gt=0, le=MAX_OFFER_NUMBER)
    url: StrictStr = Field(min_length=1, max_length=MAX_URL_LENGTH)


class AcceptedDTO(BaseModel):
    """What an acceptance did, and the proposals as now shown.

    Attributes:
        entry_id: The ``accepted`` row, the id "Ne plus lire" revokes.
        queued: How many of that employer's offers were queued for resolution at once.
        confirmed: Whether the Offer it was accepted from had its posting read and stored.
        state: The proposals as now shown; ``null`` when they could not be read after the
            acceptance, which stands.
    """

    entry_id: UUID
    queued: int
    confirmed: bool
    state: RegistryProposalsDTO | None


class DecidedDTO(BaseModel):
    """A decision taken, and the proposals as now shown (``null`` when they could not be read)."""

    state: RegistryProposalsDTO | None


class AcceptBody(BaseModel):
    """The body of an acceptance: the Offer number whose Brief it came from, if any."""

    model_config = ConfigDict(extra="forbid")

    offer: StrictInt | None = Field(default=None, gt=0)


class OfferBody(BaseModel):
    """The body of a match rejection: the Offer number whose match is set aside."""

    model_config = ConfigDict(extra="forbid")

    offer: StrictInt = Field(gt=0)


class RegistryProposalsEnvelope(Envelope[RegistryProposalsDTO]):
    """The envelope of the proposals' read."""


class AcceptedEnvelope(Envelope[AcceptedDTO]):
    """The envelope of an acceptance."""


class DecidedEnvelope(Envelope[DecidedDTO]):
    """The envelope of a rejection, a match rejection, an exclusion and a revocation."""


class UrlProposalEnvelope(Envelope[UrlProposalDTO]):
    """The envelope of a pasted URL's proposal."""


class UrlAcceptedEnvelope(Envelope[UrlAcceptedDTO]):
    """The envelope of a URL acceptance."""


class UrlProposalService(Protocol):
    """A pasted URL's proposal; ``propulse.pipeline.url_proposals.UrlProposals`` has it."""

    def preview(self, ref: UUID | int, url: str) -> UrlProposalView:
        """What the URL pasted for the Offer proposes; nothing is fetched."""
        ...

    def accept(self, ref: UUID | int, url: str) -> UrlAcceptance:
        """Declare it and read the pasted posting at once."""
        ...


class RegistryProposalService(Protocol):
    """The proposals; ``propulse.pipeline.registry_proposals.RegistryProposals`` has it."""

    def state(self) -> RegistryState:
        """The pending proposals, the accepted entries and those shadowed; never fetches."""
        ...

    def accept(self, probe_id: UUID, *, offer: UUID | int | None = None) -> Acceptance:
        """Declare the proposed entry; with ``offer``, confirm that offer's match too."""
        ...

    def reject(self, probe_id: UUID) -> object:
        """Set the proposed board aside for good."""
        ...

    def reject_match(self, probe_id: UUID, offer: UUID | int) -> object:
        """Set aside the posting the proposal matched for ``offer`` only."""
        ...

    def exclude(self, probe_id: UUID) -> object:
        """Never search the proposal's company again."""
        ...

    def revoke(self, entry_id: UUID) -> object:
        """End the accepted entry from the next run on."""
        ...


READ_ERRORS: Final = error_responses(HTTP_ERROR)
URL_READ_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
WRITE_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
ACCEPT_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": False,
        "content": {"application/json": {"schema": AcceptBody.model_json_schema()}},
    }
}
OFFER_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": OfferBody.model_json_schema()}},
    }
}
URL_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": UrlBody.model_json_schema()}},
    }
}
ERRORS: Final[ErrorTable] = (
    (OfferNotFound, OFFER_NOT_FOUND, HTTP_NOT_FOUND),
    (OfferNotInEvidence, INVALID_INPUT, HTTP_INVALID),
    (ProposalNotPending, PROPOSAL_NOT_PENDING, HTTP_CONFLICT),
    (EmployerAlreadyDeclared, EMPLOYER_ALREADY_DECLARED, HTTP_CONFLICT),
    (EntryNotActive, ENTRY_NOT_ACTIVE, HTTP_CONFLICT),
    (EntryRefusedJobBoard, ENTRY_ON_A_JOB_BOARD, HTTP_INVALID),
    (UrlNotProposable, URL_NOT_PROPOSABLE, HTTP_INVALID),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = ("employers_failed", FAILED_MESSAGE, HTTP_ERROR)


def _match(match: MatchedPosting) -> MatchedPostingDTO:
    return MatchedPostingDTO(
        offer_id=match.offer_id,
        title=match.title,
        location=match.location,
        url=match.url,
        similarity=match.similarity,
    )


def _entry(entry: AppEntryView) -> AppEntryDTO:
    return AppEntryDTO(
        id=entry.id,
        employer=entry.employer,
        kind=entry.kind.value,
        board=entry.board,
        host=entry.host,
        provenance=entry.provenance.value,
        accepted_at=entry.accepted_at,
        offer_ids=list(entry.offer_ids),
    )


def state_dto(state: RegistryState) -> RegistryProposalsDTO:
    """The API form of the proposals' state."""
    return RegistryProposalsDTO(
        proposals=[
            ProposalDTO(
                id=p.id,
                employer=p.employer,
                kind=p.kind.value,
                board=p.board,
                board_url=p.board_url,
                match=_match(p.match),
                matches=[_match(m) for m in p.matches],
                proposed_at=p.proposed_at,
                provenance=p.provenance.value,
            )
            for p in state.proposals
        ],
        accepted=[_entry(e) for e in state.accepted],
        shadowed=[_entry(e) for e in state.shadowed],
    )


def _answer(call: Callable[[], BaseModel]) -> JSONResponse:
    try:
        data = call()
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify(err, ERRORS, FALLBACK))
    return ok(data.model_dump(mode="json"))


def _parse_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def _accept_body(raw: bytes) -> AcceptBody | None:
    if len(raw) > MAX_BODY_BYTES:
        return None
    if not raw.strip():
        return AcceptBody()
    try:
        return AcceptBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def _offer_body(raw: bytes) -> OfferBody | None:
    if len(raw) > MAX_BODY_BYTES:
        return None
    try:
        return OfferBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def url_proposal_dto(view: UrlProposalView) -> UrlProposalDTO:
    """The API form of a pasted URL's proposal."""
    return UrlProposalDTO(
        url=view.url,
        employer=view.employer,
        kind=view.kind.value,
        host=view.host,
        tenant=view.tenant,
        site=view.site,
        board=view.board,
        reads_now=view.reads_now,
        reverses=_reverses(view.reverses),
    )


def _reverses(value: str | None) -> Literal["excluded", "revoked"] | None:
    if value == "excluded":
        return "excluded"
    return "revoked" if value == "revoked" else None


def _url_body(raw: bytes) -> UrlBody | None:
    if len(raw) > MAX_URL_BODY_BYTES:
        return None
    try:
        return UrlBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def build_employers_router(
    service: RegistryProposalService, urls: UrlProposalService | None = None
) -> APIRouter:
    """Build the registry proposals' routes around ``service``.

    Args:
        service: The probed proposals and the declarations (story 8.6a).
        urls: A pasted URL's proposal (story 8.6b); without it, its two routes are absent.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    def shown() -> RegistryProposalsDTO | None:
        """The proposals as now shown, after a committed decision; ``None`` when unreadable."""
        try:
            return state_dto(service.state())
        except Exception as err:  # the decision stands: the client reads them again
            report_failure(STATE_FAILED, err)
            return None

    def accepted(proposal_id: UUID, offer: int | None) -> AcceptedDTO:
        outcome = service.accept(proposal_id, offer=offer)
        return AcceptedDTO(
            entry_id=outcome.entry.id,
            queued=outcome.queued,
            confirmed=outcome.confirmed is not None,
            state=shown(),
        )

    def decided(decide: Callable[[], object]) -> DecidedDTO:
        decide()
        return DecidedDTO(state=shown())

    @router.get(PROPOSALS_PATH, response_model=RegistryProposalsEnvelope, responses=READ_ERRORS)
    def read_proposals() -> JSONResponse:
        return _answer(lambda: state_dto(service.state()))

    @router.post(
        ACCEPT_PATH,
        response_model=AcceptedEnvelope,
        responses=WRITE_ERRORS,
        openapi_extra=ACCEPT_BODY,
    )
    async def accept(request: Request, proposal_id: str) -> JSONResponse:
        refusal = guard.refused(request, CLIENTS)
        if refusal is not None:
            return refusal
        parsed = _parse_id(proposal_id)
        if parsed is None:
            return failure(INVALID_INPUT, f"proposal_id {BAD_ID}", HTTP_INVALID)
        body = _accept_body(await request.body())
        if body is None:
            return failure(INVALID_INPUT, BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_answer, lambda: accepted(parsed, body.offer))

    @router.post(
        REJECT_MATCH_PATH,
        response_model=DecidedEnvelope,
        responses=WRITE_ERRORS,
        openapi_extra=OFFER_BODY,
    )
    async def reject_match(request: Request, proposal_id: str) -> JSONResponse:
        refusal = guard.refused(request, CLIENTS)
        if refusal is not None:
            return refusal
        parsed = _parse_id(proposal_id)
        if parsed is None:
            return failure(INVALID_INPUT, f"proposal_id {BAD_ID}", HTTP_INVALID)
        body = _offer_body(await request.body())
        if body is None:
            return failure(INVALID_INPUT, OFFER_BODY_MESSAGE, HTTP_INVALID)
        offer = body.offer
        return await run_in_threadpool(
            _answer, lambda: decided(lambda: service.reject_match(parsed, offer))
        )

    async def _decide(
        request: Request, ident: str, decide: Callable[[UUID], object]
    ) -> JSONResponse:
        refusal = guard.refused(request, CLIENTS)
        if refusal is not None:
            return refusal
        parsed = _parse_id(ident)
        if parsed is None:
            return failure(INVALID_INPUT, f"id {BAD_ID}", HTTP_INVALID)
        return await run_in_threadpool(_answer, lambda: decided(lambda: decide(parsed)))

    @router.post(REJECT_PATH, response_model=DecidedEnvelope, responses=WRITE_ERRORS)
    async def reject(request: Request, proposal_id: str) -> JSONResponse:
        return await _decide(request, proposal_id, service.reject)

    @router.post(EXCLUDE_PATH, response_model=DecidedEnvelope, responses=WRITE_ERRORS)
    async def exclude(request: Request, proposal_id: str) -> JSONResponse:
        return await _decide(request, proposal_id, service.exclude)

    @router.post(REVOKE_PATH, response_model=DecidedEnvelope, responses=WRITE_ERRORS)
    async def revoke(request: Request, entry_id: str) -> JSONResponse:
        return await _decide(request, entry_id, service.revoke)

    if urls is not None:
        _add_url_routes(router, urls, shown)
    return router


def _add_url_routes(
    router: APIRouter,
    urls: UrlProposalService,
    shown: Callable[[], RegistryProposalsDTO | None],
) -> None:
    """Add a pasted URL's proposal and its acceptance (story 8.6b)."""

    def accepted(offer: int, url: str) -> UrlAcceptedDTO:
        outcome = urls.accept(offer, url)
        found = outcome.found
        confirmed = outcome.confirmed is not None
        unknown = found is None or found.sitemaps is None
        return UrlAcceptedDTO(
            entry_id=outcome.entry.id,
            queued=outcome.queued,
            confirmed=confirmed,
            sitemaps=None if found is None or found.sitemaps is None else len(found.sitemaps),
            sitemaps_unknown=confirmed and unknown,
            degraded=found is not None and found.degraded,
            cause=None if found is None or not found.degraded else found.cause,
            reverses=_reverses(outcome.reverses),
            state=shown(),
        )

    @router.post(
        URL_PROPOSAL_PATH,
        response_model=UrlProposalEnvelope,
        responses=URL_READ_ERRORS,
        openapi_extra=URL_BODY,
    )
    async def read_url_proposal(request: Request) -> JSONResponse:
        refusal = guard.refused(request, CLIENTS)
        if refusal is not None:
            return refusal
        body = _url_body(await request.body())
        if body is None:
            return failure(INVALID_INPUT, URL_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(
            _answer, lambda: url_proposal_dto(urls.preview(body.offer, body.url))
        )

    @router.post(
        URL_ACCEPT_PATH,
        response_model=UrlAcceptedEnvelope,
        responses=WRITE_ERRORS,
        openapi_extra=URL_BODY,
    )
    async def accept_url(request: Request) -> JSONResponse:
        refusal = guard.refused(request, CLIENTS)
        if refusal is not None:
            return refusal
        body = _url_body(await request.body())
        if body is None:
            return failure(INVALID_INPUT, URL_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_answer, lambda: accepted(body.offer, body.url))
