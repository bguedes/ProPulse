"""The board probe: a digest company's public board, proposed (story 8.6a, ADR-0010 amended).

:class:`RegistryProber` is run by the resolution worker once a sweep succeeded and left the
queue empty, so always after the night's declared reads, and in a thread of its own so an
acceptance's queued offers never wait on it. It runs at most every ``interval``, measured from
the last run the store recorded, so a restart does not probe again early.

**Who is probed.** A digest company (no manual Offer counts) that no registry alias matches,
with at least one Offer that is not discarded: stored within ``offer_window``, whose
Application is not ``rejected`` (no other status ends an Application today: nothing is
archived), and eligible the way resolution is, its latest Score at or above the threshold or
its text too thin to score (quick fix QF-2). Never a company on the denylist, shorter than three
characters, excluded by Bruno ("Ne plus chercher cette entreprise", or an entry he revoked), or
with a pending proposal; a company whose board he set aside only once a newer digest Offer
arrived. Busiest first, at most ``max_companies``.

**How.** The slugs derived from its name alone are tried on the Greenhouse, Lever and Ashby
list endpoints, in one careers run (GET, the honest user agent, ``robots.txt``, at least one
second per host, the per-host cap), each try only when
:func:`~propulse.domain.registry_proposals.probe_due` allows it and the run's own tally of the
host leaves room under ``requests_per_host`` (a first contact costs two: ``robots.txt`` and the
list). A host that answers a 429 or a 5xx, fails at the network, or closes is left alone for
the rest of the run; a 429 or a 5xx is also stored as a back-off, honouring ``Retry-After``,
and the host is skipped by later runs until it ends. Between two tries the run stops when the
worker is stopping or ``max_seconds`` have passed.

**What is proposed.** A board listing a posting that matches one of the company's digest offers
at the resolution floor, with the location check
(:func:`~propulse.domain.resolution.rank_candidates`), and that is the company's own
(:func:`~propulse.domain.registry_proposals.board_is_the_company`: Greenhouse's board name, read
with one more GET of its documented board endpoint, must match the company; Lever and Ashby give
no name, so two of its offers must match). The company's remaining tries are then skipped. A
board that matches nothing, or is not the company's, is ``board_without_match``; a 404 is
``not_found``; anything else is ``unreachable``.

Each run first compacts the negative probe rows past their retry window. One
``careers.probe.run`` entry per run, written even when the run raised, names the hosts asked,
the counts, the outcomes and the companies that received a request, by keyed hash only. A probe
that cannot be stored is emitted (``careers.probe_write_failed``) and the run goes on; offer and
company text are never emitted.
"""

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from propulse import observability
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.careers import PostingRef
from propulse.domain.components import Component
from propulse.domain.employers import AtsKind, EmployerRegistry, RegistryLike, registry_now
from propulse.domain.offers import MANUAL_SOURCE, Offer
from propulse.domain.registry_proposals import (
    NOT_FOUND_RETRY,
    PROBE_HOSTS,
    PROBE_KINDS,
    UNREACHABLE_RETRY,
    BoardRead,
    BoardStatus,
    HostBackoff,
    MatchedPosting,
    NewProbe,
    ProbeLimits,
    ProbeOutcome,
    RetryCutoffs,
    backoff_delay,
    board_is_the_company,
    company_hash,
    company_key,
    derive_slugs,
    excluded_companies,
    is_probeable,
    latest_probes,
    latest_rejections,
    pending_probes,
    probe_due,
    probe_run_key,
)
from propulse.domain.resolution import rank_candidates
from propulse.domain.scorable import has_insufficient_text
from propulse.domain.scoring import OfferScore
from propulse.ports.careers import CareersFetcher, CareersRun
from propulse.ports.employer_registry import EmployerRegistryRepository
from propulse.ports.offers import OfferRepository

RUN_EVENT: Final = "careers.probe.run"
WRITE_FAILED_EVENT: Final = "careers.probe_write_failed"
COMPACT_FAILED_EVENT: Final = "careers.probe_compaction_failed"
FIRST_CONTACT: Final = 2
"""A first request to a host costs two: its ``robots.txt``, then the request."""
STOPPED: Final = "stopped"
TIMED_OUT: Final = "timed_out"

type BoardProbe = Callable[[CareersRun, AtsKind, str], BoardRead]
type BoardName = Callable[[CareersRun, AtsKind, str], str | None]
type WallClock = Callable[[], datetime]
type Monotonic = Callable[[], float]
type Secret = Callable[[], bytes]
type ShouldStop = Callable[[], bool]
type Try = tuple[str, AtsKind]
"""One board to try: its slug and its kind."""


class Scores(Protocol):
    """The latest Scores (``ports.scoring.ScoreRepository.current``)."""

    def current(self, offer_ids: Iterable[UUID]) -> dict[UUID, OfferScore]:
        """Each given Offer's latest Score."""
        ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _never() -> bool:
    return False


def _no_name(run: CareersRun, kind: AtsKind, slug: str) -> str | None:
    return None


@dataclass(frozen=True)
class DigestCompany:
    """A company seen in the digests, with its offers still worth reading.

    Attributes:
        key: Its normalised name.
        name: Its name, as its first stored offer spells it.
        offers: Its eligible digest offers, oldest first.
        newest_at: When its newest digest offer was stored.
    """

    key: str
    name: str
    offers: tuple[Offer, ...]
    newest_at: str


@dataclass
class ProbeTally:
    """What one probe run did: requests per host, outcomes, companies and stopped hosts."""

    requests: dict[str, int] = field(default_factory=dict)
    outcomes: dict[str, int] = field(default_factory=dict)
    companies: list[str] = field(default_factory=list)
    stopped: set[str] = field(default_factory=set)
    exhausted: set[str] = field(default_factory=set)
    ended: str | None = None

    @property
    def proposed(self) -> int:
        """How many proposals the run stored."""
        return self.outcomes.get(ProbeOutcome.PROPOSED.value, 0)


def digest_companies(offers: Iterable[Offer], registry: EmployerRegistry) -> list[DigestCompany]:
    """The digest companies no registry alias matches, busiest first.

    Manual Offers are left out: their company never came from a digest.
    """
    grouped: dict[str, list[Offer]] = {}
    for offer in sorted(offers, key=lambda o: o.first_seen_at):
        key = company_key(offer.company)
        if offer.source == MANUAL_SOURCE or not key:
            continue
        grouped.setdefault(key, []).append(offer)
    found = [
        DigestCompany(key, own[0].company, tuple(own), max(o.first_seen_at for o in own))
        for key, own in grouped.items()
        if registry.employer_for(own[0].company) is None
    ]
    return sorted(found, key=lambda company: (-len(company.offers), company.key))


def matched_postings(
    offers: Sequence[Offer], postings: Sequence[PostingRef]
) -> tuple[MatchedPosting, ...]:
    """Each offer's best posting at the resolution floor, with the location check; best first."""
    found: list[MatchedPosting] = []
    for offer in offers:
        candidates = rank_candidates(offer, postings)
        if candidates:
            top = candidates[0]
            found.append(MatchedPosting(offer.id, top.title, top.location, top.url, top.similarity))
    return tuple(sorted(found, key=lambda match: -match.similarity))


class RegistryProber:
    """Probes digest companies' public boards and stores what each try came to."""

    def __init__(  # noqa: PLR0913 - the probe's whole wiring, bound once
        self,
        registry: RegistryLike,
        offers: OfferRepository,
        store: EmployerRegistryRepository,
        fetcher: CareersFetcher,
        probe: BoardProbe,
        limits: ProbeLimits,
        *,
        threshold: int,
        scores: Scores,
        application: Callable[[UUID], Application | None],
        secret: Secret,
        name: BoardName = _no_name,
        now: WallClock = _utc_now,
        clock: Monotonic = time.monotonic,
    ) -> None:
        """Wire the probe.

        Args:
            registry: The registry, or what reads it now: its declared companies are skipped.
            offers: The Offer store, whose digest offers name the companies.
            store: The probes, declarations, back-offs and runs.
            fetcher: Opens the careers run every probe goes through.
            probe: Probes one board slug through a run (``adapters.careers.probe_board``).
            limits: The probe's caps (``careers.toml``).
            threshold: The Score at or above which an Offer is worth reading.
            scores: The latest Scores.
            application: An Offer's Application, or ``None``.
            secret: The install's secret, for the audit's keyed company hashes.
            name: Reads a board's own name where the API gives one (``board_name``).
            now: The timezone-aware wall clock, for the windows and the run key.
            clock: A monotonic clock, in seconds, for the run's wall-clock cap.
        """
        self._registry = registry
        self._offers = offers
        self._store = store
        self._fetcher = fetcher
        self._probe = probe
        self._name = name
        self._limits = limits
        self._threshold = threshold
        self._scores = scores
        self._application = application
        self._secret = secret
        self._now = now
        self._clock = clock

    def _stamp(self, delta: timedelta = timedelta()) -> str:
        return observability.format_timestamp(self._now() - delta)

    def interval_passed(self) -> bool:
        """Whether ``interval`` has passed since the last run the store recorded.

        Raises:
            StoreError: The store could not be read.
        """
        last = self._store.last_run_at()
        return last is None or last < self._stamp(self._limits.interval)

    def _eligible(self, offers: list[Offer]) -> list[Offer]:
        """The offers not discarded (see the module): recent, not rejected, worth reading."""
        since = self._stamp(self._limits.offer_window)
        recent = [o for o in offers if o.source != MANUAL_SOURCE and o.first_seen_at >= since]
        scores = self._scores.current(o.id for o in recent)
        kept: list[Offer] = []
        for offer in recent:
            score = scores.get(offer.id)
            worth = (score is not None and score.score >= self._threshold) or (
                has_insufficient_text(offer)
            )
            if not worth:
                continue
            application = self._application(offer.id)
            if application is not None and application.status is ApplicationStatus.REJECTED:
                continue
            kept.append(offer)
        return kept

    def due(self) -> list[tuple[DigestCompany, tuple[Try, ...]]]:
        """The companies this run would probe, each with the tries due, busiest first.

        Raises:
            StoreError: The store could not be read.
        """
        limits = self._limits
        if limits.max_companies <= 0:
            return []
        registry = registry_now(self._registry)
        probes = self._store.probes()
        declarations = self._store.declarations()
        pending = {probe.company_key for probe in pending_probes(probes, declarations)}
        excluded = excluded_companies(declarations)
        rejected = latest_rejections(declarations)
        latest = latest_probes(probes)
        cutoffs = RetryCutoffs(self._stamp(NOT_FOUND_RETRY), self._stamp(UNREACHABLE_RETRY))
        chosen: list[tuple[DigestCompany, tuple[Try, ...]]] = []
        for company in digest_companies(self._eligible(self._offers.list()), registry):
            if len(chosen) >= limits.max_companies:
                break
            if company.key in pending or company.key in excluded:
                continue
            if not is_probeable(company.name, limits.denylist):
                continue
            set_aside = rejected.get(company.key)
            if set_aside is not None and company.newest_at <= set_aside:
                continue  # a board was set aside: wait for a newer digest offer
            tries = tuple(
                (slug, kind)
                for slug in derive_slugs(company.name, limits.max_slugs)
                for kind in PROBE_KINDS
                if probe_due(latest.get((company.key, kind, slug)), cutoffs, company.newest_at)
            )
            if tries:
                chosen.append((company, tries))
        return chosen

    def run_if_due(self, should_stop: ShouldStop = _never) -> ProbeTally | None:
        """Probe when ``interval`` has passed since the last recorded run; see :meth:`run`.

        Returns:
            What the run did, or ``None`` when it was not due or nothing was due.

        Raises:
            StoreError: The store could not be read.
        """
        if not self.interval_passed():
            return None
        return self.run(should_stop)

    def run(self, should_stop: ShouldStop = _never) -> ProbeTally | None:
        """Probe the companies due, in one careers run; emit ``careers.probe.run``.

        With nothing due, no run is opened, nothing is sent and nothing is emitted.

        Returns:
            What the run did, or ``None`` when nothing was due.

        Raises:
            StoreError: The store could not be read before the run; nothing was probed.
        """
        self._compact()
        chosen = self.due()
        if not chosen:
            return None
        run_key = probe_run_key(self._stamp())
        self._store.start_run(run_key)
        secret = self._secret()
        tally = ProbeTally()
        deadline = self._clock() + self._limits.max_seconds
        backoffs = self._store.backoffs()
        now = self._stamp()
        tally.stopped |= {host for host, until in backoffs.items() if until > now}
        try:
            with self._fetcher.run(run_key) as run:
                for company, tries in chosen:
                    if self._stopping(should_stop, deadline, tally):
                        break
                    asked = self._probe_company(
                        run, company, tries, run_key, tally, should_stop, deadline
                    )
                    if asked:
                        tally.companies.append(company_hash(company.name, secret))
        finally:
            self._emit(run_key, tally)
        return tally

    def _stopping(self, should_stop: ShouldStop, deadline: float, tally: ProbeTally) -> bool:
        if should_stop():
            tally.ended = STOPPED
        elif self._clock() >= deadline:
            tally.ended = TIMED_OUT
        return tally.ended is not None

    def _compact(self) -> None:
        try:
            self._store.compact_negative_probes()
        except Exception as err:  # retention is housekeeping: the probe goes on
            observability.emit(
                COMPACT_FAILED_EVENT,
                component=Component.CAREERS,
                level="warning",
                status="failed",
                payload=observability.describe_error(err),
            )

    def _room(self, run: CareersRun, host: str, extra: int = 0) -> bool:
        """Whether one more request (and ``extra``) fits under the host's cap, per the run."""
        tally = run.tallies.get(host)
        sent = 0 if tally is None else tally.requests
        cost = (FIRST_CONTACT if sent == 0 else 1) + extra
        return sent + cost <= self._limits.requests_per_host

    def _probe_company(  # noqa: PLR0913 - one company's tries, under the run's limits
        self,
        run: CareersRun,
        company: DigestCompany,
        tries: tuple[Try, ...],
        run_key: str,
        tally: ProbeTally,
        should_stop: ShouldStop,
        deadline: float,
    ) -> bool:
        """Try the company's boards; whether any request was sent for it."""
        asked = False
        for slug, kind in tries:
            if self._stopping(should_stop, deadline, tally):
                return asked
            host = PROBE_HOSTS[kind]
            if host in tally.stopped or host in tally.exhausted:
                continue
            if not self._room(run, host):
                tally.exhausted.add(host)
                continue
            read = self._probe(run, kind, slug)
            asked = True
            self._count(run, host, tally)
            self._after(read, host, tally)
            outcome, cause, matches = self._judge(run, company, kind, slug, read, tally)
            tally.outcomes[outcome.value] = tally.outcomes.get(outcome.value, 0) + 1
            self._store_probe(
                NewProbe(
                    company=company.name,
                    company_key=company.key,
                    kind=kind,
                    slug=slug,
                    outcome=outcome,
                    cause=cause,
                    matches=matches,
                    run_key=run_key,
                ),
            )
            if outcome is ProbeOutcome.PROPOSED:
                break
        return asked

    @staticmethod
    def _count(run: CareersRun, host: str, tally: ProbeTally) -> None:
        recorded = run.tallies.get(host)
        tally.requests[host] = 0 if recorded is None else recorded.requests

    def _after(self, read: BoardRead, host: str, tally: ProbeTally) -> None:
        """Leave the host alone for the run when it asked; store a 429 or a 5xx as a back-off."""
        if read.stop_host:
            tally.stopped.add(host)
        if not read.backoff or read.http_status is None:
            return
        until = observability.format_timestamp(self._now() + backoff_delay(read.retry_after_s))
        try:
            self._store.add_backoff(HostBackoff(host, read.http_status, until))
        except Exception as err:  # the run already leaves the host alone
            observability.emit(
                WRITE_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                status="failed",
                payload={"host": host, **observability.describe_error(err)},
            )

    def _judge(  # noqa: PLR0913 - one read's verdict
        self,
        run: CareersRun,
        company: DigestCompany,
        kind: AtsKind,
        slug: str,
        read: BoardRead,
        tally: ProbeTally,
    ) -> tuple[ProbeOutcome, str | None, tuple[MatchedPosting, ...]]:
        if read.status is BoardStatus.NOT_FOUND:
            return ProbeOutcome.NOT_FOUND, read.cause, ()
        if read.status is not BoardStatus.FOUND:
            return ProbeOutcome.UNREACHABLE, read.cause, ()
        matches = matched_postings(company.offers, read.postings)
        if not matches:
            return ProbeOutcome.BOARD_WITHOUT_MATCH, None, ()
        name = None
        host = PROBE_HOSTS[kind]
        if host not in tally.stopped and self._room(run, host):
            name = self._name(run, kind, slug)
            self._count(run, host, tally)
        own, cause = board_is_the_company(company.name, name, matches)
        if not own:
            return ProbeOutcome.BOARD_WITHOUT_MATCH, cause, ()
        return ProbeOutcome.PROPOSED, None, matches

    def _store_probe(self, probe: NewProbe) -> None:
        try:
            self._store.add_probe(probe)
        except Exception as err:  # one unstored probe must not end the run
            observability.emit(
                WRITE_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                run_key=probe.run_key,
                status="failed",
                payload={"kind": probe.kind.value, **observability.describe_error(err)},
            )

    @staticmethod
    def _emit(run_key: str, tally: ProbeTally) -> None:
        observability.emit(
            RUN_EVENT,
            component=Component.CAREERS,
            run_key=run_key,
            status=tally.ended or "ok",
            payload={
                "hosts": tuple(sorted(h for h, n in tally.requests.items() if n > 0)),
                "requests": sum(tally.requests.values()),
                "companies": tuple(tally.companies),
                "proposed": tally.proposed,
                **{f"outcome_{name}": count for name, count in sorted(tally.outcomes.items())},
                "stopped_hosts": tuple(sorted(tally.stopped)),
                "capped_hosts": tuple(sorted(tally.exhausted)),
            },
            detail={
                "requests_per_host": dict(sorted(tally.requests.items())),
                "outcomes": dict(sorted(tally.outcomes.items())),
            },
        )
