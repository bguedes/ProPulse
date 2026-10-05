"""Story 8.6a: the board probe proposes a digest company's own public board, politely."""

import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import board_name, probe_board
from propulse.config.careers import DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.domain.registry_proposals import (
    BOARD_NAME_MISMATCH,
    UNVERIFIED_SINGLE_MATCH,
    Declaration,
    DeclarationAction,
    Denylist,
    MatchedPosting,
    ProbeLimits,
    ProbeOutcome,
    Provenance,
    StoredProbe,
    company_hash,
    company_key,
)
from propulse.domain.scoring import OfferScore
from propulse.pipeline.registry_probe import (
    RUN_EVENT,
    WRITE_FAILED_EVENT,
    RegistryProber,
    matched_postings,
)
from propulse.pipeline.resolution import PROBE_FAILED_EVENT, ResolutionWorker
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.registry import (
    NOW,
    ListedOffers,
    MemoryEmployerRegistry,
    ScriptedFetcher,
    digest_offer,
    stamp,
)
from tests.fixtures.resolution import MemoryResolutions
from tests.unit.adapters.careers.captured import CAPTURED
from tests.unit.adapters.careers.readers import FakeRun

SECRET = b"\x07" * 32
DENYLIST = Denylist(DEFAULT_DENYLIST, DEFAULT_DENYLIST_EXACT)
LIMITS = ProbeLimits(max_companies=15, max_slugs=2, requests_per_host=40, denylist=DENYLIST)
GH = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
GH_BOARD = "https://boards-api.greenhouse.io/v1/boards/{}"
LV = "https://api.lever.co/v0/postings/{}?mode=json"
AB = "https://api.ashbyhq.com/posting-api/job-board/{}"
LEVER_BOARD = (CAPTURED / "lever_board.json").read_bytes()
GREENHOUSE_BOARD = (CAPTURED / "greenhouse_board.json").read_bytes()
DELIVERY_LEAD = "https://jobs.lever.co/adventureworks/c94ba45c-ea6f-cfae-d4c0-769f8a002651"
API_HOSTS = {"boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com"}
AW_DELIVERY = digest_offer("Adventure Works", "Delivery Lead", location="Brussels", number=1)
AW_BACKEND = digest_offer("Adventure Works", "Backend Engineer", location="Lyon", number=2)
LITWARE = digest_offer("Litware", "Network Engineer", location="Paris", number=3)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Scores:
    """The latest Scores, by Offer id."""

    def __init__(self, scores: dict[UUID, int] | None = None) -> None:
        self.scores = scores or {}

    def current(self, offer_ids: Iterable[UUID]) -> dict[UUID, OfferScore]:
        wanted = set(offer_ids)
        return {
            offer_id: OfferScore.model_construct(score=score)
            for offer_id, score in self.scores.items()
            if offer_id in wanted
        }


def _prober(  # noqa: PLR0913 - the probe's wiring, for a test
    offers: list[Offer],
    store: MemoryEmployerRegistry,
    run: FakeRun,
    *,
    registry: EmployerRegistry | None = None,
    limits: ProbeLimits = LIMITS,
    scores: dict[UUID, int] | None = None,
    applications: dict[UUID, ApplicationStatus] | None = None,
    clock: Callable[[], float] = lambda: 0.0,
) -> tuple[RegistryProber, ScriptedFetcher]:
    fetcher = ScriptedFetcher(run)
    statuses = applications or {}

    def application(offer_id: UUID) -> Application | None:
        status = statuses.get(offer_id)
        return None if status is None else Application.model_construct(status=status)

    prober = RegistryProber(
        registry or EmployerRegistry(),
        ListedOffers(offers),
        store,
        fetcher,
        probe_board,
        limits,
        threshold=50,
        scores=Scores(scores),
        application=application,
        secret=lambda: SECRET,
        name=board_name,
        now=lambda: NOW,
        clock=clock,
    )
    return prober, fetcher


def _outcomes(store: MemoryEmployerRegistry) -> list[tuple[AtsKind, str, ProbeOutcome, str | None]]:
    return [(p.kind, p.slug, p.outcome, p.cause) for p in store.stored_probes]


def test_an_unnamed_board_matching_two_offers_is_proposed(sink: RecordingSink) -> None:
    store = MemoryEmployerRegistry()
    run = FakeRun(pages={LV.format("adventureworks"): LEVER_BOARD})
    prober, fetcher = _prober([AW_DELIVERY, AW_BACKEND], store, run)

    tally = prober.run()

    assert run.reads == [GH.format("adventureworks"), LV.format("adventureworks")]
    assert _outcomes(store) == [
        (AtsKind.GREENHOUSE, "adventureworks", ProbeOutcome.NOT_FOUND, "http_404"),
        (AtsKind.LEVER, "adventureworks", ProbeOutcome.PROPOSED, None),
    ]
    proposal = store.stored_probes[1]
    assert {m.offer_id for m in proposal.matches} == {AW_DELIVERY.id, AW_BACKEND.id}
    assert proposal.matches[0] == MatchedPosting(
        AW_DELIVERY.id, "Delivery Lead", "Brussels", DELIVERY_LEAD, 1000
    )
    assert tally is not None and tally.proposed == 1
    assert len(fetcher.keys) == 1  # one careers run for the whole probe
    assert len(store.runs) == 1  # recorded, so a restart waits the interval


def test_an_unnamed_board_matching_one_offer_is_not_proposed() -> None:
    store = MemoryEmployerRegistry()
    run = FakeRun(pages={LV.format("adventureworks"): LEVER_BOARD})
    prober, _ = _prober([AW_DELIVERY], store, run)

    prober.run()

    lever = [o for o in _outcomes(store) if o[0] is AtsKind.LEVER]
    assert lever[0] == (
        AtsKind.LEVER,
        "adventureworks",
        ProbeOutcome.BOARD_WITHOUT_MATCH,
        UNVERIFIED_SINGLE_MATCH,
    )
    assert all(p.matches == () for p in store.stored_probes)


def test_a_named_board_is_proposed_when_its_name_is_the_companys() -> None:
    store = MemoryEmployerRegistry()
    pages: dict[str, FetchResult | bytes] = {
        GH.format("litware"): GREENHOUSE_BOARD,
        GH_BOARD.format("litware"): b'{"name": "Litware", "content": ""}',
    }
    run = FakeRun(pages=pages)
    prober, _ = _prober([LITWARE], store, run)

    prober.run()

    assert run.reads == [GH.format("litware"), GH_BOARD.format("litware")]
    assert _outcomes(store) == [(AtsKind.GREENHOUSE, "litware", ProbeOutcome.PROPOSED, None)]


def test_a_named_board_of_another_company_is_a_homonym_not_a_proposal() -> None:
    store = MemoryEmployerRegistry()
    pages: dict[str, FetchResult | bytes] = {
        GH.format("litware"): GREENHOUSE_BOARD,
        GH_BOARD.format("litware"): b'{"name": "Litware Logistics Brazil"}',
    }
    prober, _ = _prober([LITWARE], store, FakeRun(pages=pages))

    prober.run()

    assert _outcomes(store)[0] == (
        AtsKind.GREENHOUSE,
        "litware",
        ProbeOutcome.BOARD_WITHOUT_MATCH,
        BOARD_NAME_MISMATCH,
    )


def test_a_board_without_a_matching_posting_is_recorded_and_not_proposed() -> None:
    store = MemoryEmployerRegistry()
    chef = digest_offer("Adventure Works", "Chef de cuisine", location="Brussels")
    prober, _ = _prober([chef], store, FakeRun(pages={LV.format("adventureworks"): LEVER_BOARD}))

    prober.run()

    outcomes = {(p.kind, p.slug): p.outcome for p in store.stored_probes}
    assert outcomes[(AtsKind.LEVER, "adventureworks")] is ProbeOutcome.BOARD_WITHOUT_MATCH
    assert len(store.stored_probes) == 6  # 2 slugs x 3 boards, none proposed


def test_a_title_that_only_half_matches_in_another_city_fails_the_location_check() -> None:
    postings = probe_board(
        FakeRun(pages={LV.format("x"): LEVER_BOARD}), AtsKind.LEVER, "x"
    ).postings
    near = digest_offer("Adventure Works", "Delivery Lead Manager", location="Brussels")
    far = near.model_copy(update={"location": "Lyon"})

    assert matched_postings([near], postings)
    assert matched_postings([far], postings) == ()


@pytest.mark.parametrize("company", ["Jobgether", "AI", "Randstad Digital", "LinkedIn", "Spring"])
def test_a_denylisted_or_short_company_is_never_probed(company: str) -> None:
    run = FakeRun()
    prober, fetcher = _prober(
        [digest_offer(company, "Data Architect")], MemoryEmployerRegistry(), run
    )

    assert prober.run() is None
    assert run.reads == []
    assert fetcher.keys == []


def test_a_declared_company_and_a_manual_offer_are_never_probed() -> None:
    declared = Employer(
        name="Wide World Importers",
        aliases=("Wide World Importers",),
        kind=AtsKind.ASHBY,
        board="wideworldimporters",
    )
    offers = [
        digest_offer("Wide World Importers", "Data Architect", number=1),
        digest_offer("Litware", "Network Engineer", number=2, source="manual"),
    ]
    run = FakeRun()
    prober, _ = _prober(
        offers, MemoryEmployerRegistry(), run, registry=EmployerRegistry((declared,))
    )

    prober.run()

    assert run.reads == []


SCORABLE = "Concevoir des architectures RAG et accompagner l'avant-vente. " * 6


def test_only_offers_not_discarded_name_a_company() -> None:
    old = digest_offer("Old Corp", "Data Architect", number=1, seen=NOW - timedelta(days=61))
    rejected = digest_offer("Refused Corp", "Data Architect", number=2)
    low = digest_offer("Low Corp", "Data Architect", number=3).model_copy(
        update={"snippet": SCORABLE}
    )
    high = digest_offer("High Corp", "Data Architect", number=4).model_copy(
        update={"snippet": SCORABLE}
    )
    unscored = digest_offer("Unscored Corp", "Data Architect", number=5).model_copy(
        update={"snippet": SCORABLE}
    )
    store = MemoryEmployerRegistry()
    prober, _ = _prober(
        [old, rejected, low, high, unscored],
        store,
        FakeRun(),
        scores={low.id: 30, high.id: 70},
        applications={rejected.id: ApplicationStatus.REJECTED},
    )

    prober.run()

    assert {p.company for p in store.stored_probes} == {"High Corp"}


def test_the_busiest_companies_come_first_within_the_company_cap() -> None:
    offers = [
        digest_offer("Litware", "Network Engineer", number=1),
        digest_offer("Wide World Importers", "Data Architect", number=2),
        digest_offer("Wide World Importers", "Senior Data Engineer", number=3),
    ]
    store = MemoryEmployerRegistry()
    prober, _ = _prober(offers, store, FakeRun(), limits=replace(LIMITS, max_companies=1))

    prober.run()

    assert {p.company for p in store.stored_probes} == {"Wide World Importers"}


def test_at_most_max_slugs_per_company_are_tried() -> None:
    store = MemoryEmployerRegistry()
    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], store, run, limits=replace(LIMITS, max_slugs=1))

    prober.run()

    assert {p.slug for p in store.stored_probes} == {"adventureworks"}
    assert len(run.reads) == 3


def test_each_api_host_gets_at_most_its_probe_cap_by_the_runs_own_tally() -> None:
    offers = [digest_offer(f"Company {n} Ltd x", "Data Architect", number=n) for n in range(1, 9)]
    store = MemoryEmployerRegistry()
    run = FakeRun()
    prober, _ = _prober(offers, store, run, limits=replace(LIMITS, requests_per_host=4))

    tally = prober.run()

    per_host = {
        host: sum(1 for url in run.reads if url.split("/")[2] == host) for host in API_HOSTS
    }
    assert per_host == {host: 4 for host in API_HOSTS}  # the run's tally, at the cap
    assert tally is not None
    assert tally.exhausted == API_HOSTS


def test_a_429_stops_that_host_and_backs_off_across_runs() -> None:
    busy = FetchResult(
        GH.format("adventureworks"), FetchStatus.HTTP_ERROR, http_status=429, retry_after="7200"
    )
    run = FakeRun(pages={GH.format("adventureworks"): busy})
    store = MemoryEmployerRegistry()
    prober, _ = _prober([AW_DELIVERY, LITWARE], store, run)

    tally = prober.run()

    assert [url for url in run.reads if "greenhouse" in url] == [GH.format("adventureworks")]
    assert tally is not None and "boards-api.greenhouse.io" in tally.stopped
    (backoff,) = store.stored_backoffs
    assert backoff.host == "boards-api.greenhouse.io"
    assert backoff.http_status == 429
    assert backoff.until == stamp(NOW + timedelta(hours=2))
    assert store.stored_probes[0].cause == "http_429"

    later = FakeRun()
    again, _ = _prober([digest_offer("Contoso", "Data Architect", number=9)], store, later)
    again.run()
    assert not any("greenhouse" in url for url in later.reads)  # still backed off
    assert later.reads


def test_a_network_error_stops_that_host_for_the_run() -> None:
    lost = FetchResult(GH.format("adventureworks"), FetchStatus.NETWORK_ERROR)
    run = FakeRun(pages={GH.format("adventureworks"): lost})
    prober, _ = _prober([AW_DELIVERY, LITWARE], MemoryEmployerRegistry(), run)

    prober.run()

    assert [url for url in run.reads if "greenhouse" in url] == [GH.format("adventureworks")]


def _stored(
    outcome: ProbeOutcome,
    kind: AtsKind,
    slug: str,
    days_ago: float,
    matches: tuple[MatchedPosting, ...] = (),
) -> StoredProbe:
    return StoredProbe(
        company="Adventure Works",
        company_key=company_key("Adventure Works"),
        kind=kind,
        slug=slug,
        outcome=outcome,
        cause=None,
        matches=matches,
        run_key="0" * 16,
        id=uuid7(),
        probed_at=stamp(NOW - timedelta(days=days_ago)),
    )


SLUGS = ("adventureworks", "adventure-works")


def test_a_not_found_is_not_probed_again_for_thirty_days() -> None:
    recent = [
        _stored(ProbeOutcome.NOT_FOUND, kind, s, 10)
        for s in SLUGS
        for kind in (AtsKind.GREENHOUSE, AtsKind.LEVER)
    ]
    old = [_stored(ProbeOutcome.NOT_FOUND, AtsKind.ASHBY, s, 31) for s in SLUGS]
    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], MemoryEmployerRegistry(stored_probes=recent + old), run)

    prober.run()

    assert {url.split("/")[2] for url in run.reads} == {"api.ashbyhq.com"}
    assert len(run.reads) == 2


def _declaration(
    action: DeclarationAction,
    *,
    probe: StoredProbe | None = None,
    days_ago: float = 39,
    company: str = "Adventure Works",
) -> Declaration:
    entry = None
    if action is not DeclarationAction.EXCLUDED:
        entry = Employer(name=company, aliases=(company,), kind=AtsKind.LEVER, board="aw")
    return Declaration(
        action=action,
        provenance=Provenance.PROBE,
        company=company,
        entry=entry,
        probe_id=None if probe is None else probe.id,
        id=uuid7(),
        decided_at=stamp(NOW - timedelta(days=days_ago)),
    )


def test_a_rejected_board_is_never_again_and_others_wait_for_a_newer_offer() -> None:
    match = MatchedPosting(AW_DELIVERY.id, "Delivery Lead", "Brussels", DELIVERY_LEAD, 1000)
    proposal = _stored(ProbeOutcome.PROPOSED, AtsKind.LEVER, "adventureworks", 40, (match,))
    rejected = _declaration(DeclarationAction.REJECTED, probe=proposal, days_ago=39)
    store = MemoryEmployerRegistry(stored_probes=[proposal], stored_declarations=[rejected])
    stale = digest_offer("Adventure Works", "Delivery Lead", seen=NOW - timedelta(days=45))
    run = FakeRun()
    prober, _ = _prober([stale], store, run)
    prober.run()
    assert run.reads == []  # no newer digest offer since the rejection

    fresh = digest_offer("Adventure Works", "Backend Engineer", number=2)
    prober, _ = _prober([stale, fresh], store, run)
    prober.run()
    assert LV.format("adventureworks") not in run.reads  # that board, never again
    assert GH.format("adventureworks") in run.reads  # another board may be proposed


@pytest.mark.parametrize("action", [DeclarationAction.EXCLUDED, DeclarationAction.REVOKED])
def test_an_excluded_or_revoked_company_is_never_probed(action: DeclarationAction) -> None:
    store = MemoryEmployerRegistry(stored_declarations=[_declaration(action)])
    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], store, run)

    assert prober.run() is None
    assert run.reads == []


def test_a_company_with_a_pending_proposal_is_not_probed() -> None:
    match = MatchedPosting(AW_DELIVERY.id, "Delivery Lead", "Brussels", DELIVERY_LEAD, 1000)
    pending = _stored(ProbeOutcome.PROPOSED, AtsKind.LEVER, "adventureworks", 1, (match,))
    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], MemoryEmployerRegistry(stored_probes=[pending]), run)

    prober.run()

    assert run.reads == []


def test_a_board_without_match_is_checked_again_only_after_a_newer_offer() -> None:
    kinds = (AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY)
    probes = [_stored(ProbeOutcome.BOARD_WITHOUT_MATCH, k, s, 5) for s in SLUGS for k in kinds]
    old = digest_offer("Adventure Works", "Delivery Lead", seen=NOW - timedelta(days=6))
    run = FakeRun()
    prober, _ = _prober([old], MemoryEmployerRegistry(stored_probes=probes), run)
    prober.run()
    assert run.reads == []

    new = digest_offer(
        "Adventure Works", "Backend Engineer", number=2, seen=NOW - timedelta(days=1)
    )
    prober, _ = _prober([old, new], MemoryEmployerRegistry(stored_probes=probes), run)
    prober.run()
    assert len(run.reads) == 6


def test_the_run_is_audited_with_keyed_hashes_of_the_companies_asked(sink: RecordingSink) -> None:
    run = FakeRun(pages={LV.format("adventureworks"): LEVER_BOARD})
    prober, _ = _prober([AW_DELIVERY, AW_BACKEND], MemoryEmployerRegistry(), run)

    prober.run()

    (entry,) = sink.by_event(RUN_EVENT)
    assert list(entry.payload["hosts"]) == ["api.lever.co", "boards-api.greenhouse.io"]
    assert entry.payload["requests"] == 2
    assert list(entry.payload["companies"]) == [company_hash("Adventure Works", SECRET)]
    assert entry.payload["proposed"] == 1
    assert entry.payload["outcome_not_found"] == 1
    assert "Adventure" not in sink.dumps()
    assert "Delivery Lead" not in sink.dumps()


def test_the_audit_is_written_even_when_the_run_raises_and_names_only_companies_asked(
    sink: RecordingSink,
) -> None:
    class Exploding(FakeRun):
        def get(self, url: str, *, accept: str | None = None) -> FetchResult:
            raise RuntimeError("boom")

    prober, _ = _prober([AW_DELIVERY, LITWARE], MemoryEmployerRegistry(), Exploding())

    with pytest.raises(RuntimeError):
        prober.run()

    (entry,) = sink.by_event(RUN_EVENT)
    assert list(entry.payload["companies"]) == []  # the first company's request never went


def test_a_run_with_nothing_due_sends_nothing_records_nothing_and_emits_nothing(
    sink: RecordingSink,
) -> None:
    store = MemoryEmployerRegistry()
    prober, fetcher = _prober([], store, FakeRun())

    assert prober.run() is None
    assert fetcher.keys == []
    assert store.runs == []
    assert sink.by_event(RUN_EVENT) == []
    assert store.compactions == 1  # retention still runs


def test_the_interval_is_measured_from_the_last_recorded_run() -> None:
    store = MemoryEmployerRegistry(runs=[("a" * 16, stamp(NOW - timedelta(hours=11)))])
    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], store, run)
    assert prober.run_if_due() is None
    assert run.reads == []

    store.runs = [("a" * 16, stamp(NOW - timedelta(hours=13)))]
    assert prober.run_if_due() is not None
    assert run.reads


def test_the_run_stops_between_tries_when_asked_or_out_of_time(sink: RecordingSink) -> None:
    offers = [AW_DELIVERY, LITWARE]
    run = FakeRun()
    calls = [0]

    def stop_after_one() -> bool:
        calls[0] += 1
        return len(run.reads) >= 1

    prober, _ = _prober(offers, MemoryEmployerRegistry(), run)
    tally = prober.run(stop_after_one)
    assert len(run.reads) == 1
    assert tally is not None and tally.ended == "stopped"

    ticks = iter([0.0, 0.0, 0.0])
    slow = FakeRun()
    prober, _ = _prober(offers, MemoryEmployerRegistry(), slow, clock=lambda: next(ticks, 400.0))
    tally = prober.run()
    assert len(slow.reads) == 1
    assert tally is not None and tally.ended == "timed_out"
    assert sink.by_event(RUN_EVENT)[-1].status == "timed_out"


def test_a_probe_that_cannot_be_stored_is_emitted_and_the_run_goes_on(sink: RecordingSink) -> None:
    class FailingStore(MemoryEmployerRegistry):
        def add_probe(self, probe: object) -> StoredProbe:
            raise RuntimeError("disk full")

    run = FakeRun()
    prober, _ = _prober([AW_DELIVERY], FailingStore(), run)

    prober.run()

    assert len(sink.by_event(WRITE_FAILED_EVENT)) == 6
    assert len(run.reads) == 6


def _worker(probe: Callable[[Callable[[], bool]], object], **kwargs: object) -> ResolutionWorker:
    return ResolutionWorker(
        lambda offer: None,
        EmployerRegistry(),
        threshold=50,
        offers=ListedOffersById(),
        resolutions=MemoryResolutions(),
        probe=probe,
        **kwargs,  # type: ignore[arg-type]
    )


class ListedOffersById:
    """An Offer store that holds nothing."""

    def get(self, offer_id: UUID) -> Offer | None:
        return None


def test_the_worker_probes_only_after_a_sweep_that_succeeded() -> None:
    calls: list[str] = []
    now = [0.0]
    worker = _worker(lambda stop: calls.append("probe"), clock=lambda: now[0], probe_check_s=100.0)

    assert worker.probe_if_due(background=False) is False  # no sweep yet
    worker.enqueue_due()
    assert worker.probe_if_due(background=False) is True
    assert worker.probe_if_due(background=False) is False  # asked again too soon
    now[0] = 101.0
    assert worker.probe_if_due(background=False) is True
    assert calls == ["probe", "probe"]

    class Broken(MemoryResolutions):
        def due(self, *args: object, **kwargs: object) -> list[UUID]:
            raise RuntimeError("store down")

    failed = ResolutionWorker(
        lambda offer: None,
        EmployerRegistry(),
        threshold=50,
        offers=ListedOffersById(),
        resolutions=Broken(),
        probe=lambda stop: calls.append("never"),
    )
    failed.enqueue_due()
    assert failed.probe_if_due(background=False) is False


def test_a_failing_probe_is_emitted_and_the_worker_goes_on(sink: RecordingSink) -> None:
    def failing(stop: Callable[[], bool]) -> None:
        raise RuntimeError("boom")

    worker = _worker(failing)
    worker.enqueue_due()

    assert worker.probe_if_due(background=False) is True
    assert sink.by_event(PROBE_FAILED_EVENT)[0].payload["error_type"] == "RuntimeError"


def test_the_worker_does_not_probe_while_an_offer_waits() -> None:
    calls: list[str] = []
    registry = EmployerRegistry(
        (
            Employer(
                name="Thales",
                aliases=("Thales",),
                kind=AtsKind.PHENOM,
                sitemaps=("https://careers.thalesgroup.com/s.xml",),
            ),
        )
    )
    worker = ResolutionWorker(
        lambda offer: None,
        registry,
        threshold=50,
        offers=ListedOffersById(),
        resolutions=MemoryResolutions(),
        probe=lambda stop: calls.append("x"),
    )
    worker.enqueue_due()
    assert worker._put(digest_offer("Thales", "Architecte IA"))  # noqa: SLF001 - the queue's state

    assert worker.probe_if_due(background=False) is False
    assert calls == []


def test_the_worker_loop_sweeps_first_then_probes_once_off_its_thread() -> None:
    events: list[str] = []
    probed = threading.Event()

    class Sweeping(MemoryResolutions):
        def due(self, *args: object, **kwargs: object) -> list[UUID]:
            events.append("sweep")
            return []

    def probe(stop: Callable[[], bool]) -> None:
        events.append(f"probe:{threading.current_thread().name}")
        probed.set()

    worker = ResolutionWorker(
        lambda offer: None,
        EmployerRegistry(),
        threshold=50,
        offers=ListedOffersById(),
        resolutions=Sweeping(),
        probe=probe,
        queue_poll_s=0.01,
    )
    worker.start()
    try:
        assert probed.wait(5)
    finally:
        worker.stop()

    assert events[0] == "sweep"
    assert events.count("probe:propulse-probe") == 1  # once, on a thread of its own
    assert [e for e in events if e.startswith("probe")] == ["probe:propulse-probe"]


def test_stopping_the_worker_tells_a_running_probe_to_stop() -> None:
    started = threading.Event()
    seen: list[bool] = []

    def probe(stop: Callable[[], bool]) -> None:
        started.set()
        while not stop():
            threading.Event().wait(0.01)
        seen.append(stop())

    worker = _worker(probe, queue_poll_s=0.01)
    worker.start()
    assert started.wait(5)
    worker.stop()

    assert seen == [True]
