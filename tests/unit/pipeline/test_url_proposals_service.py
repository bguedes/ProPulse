"""Story 8.6b: a pasted apply URL proposes its employer, declared and read in one click."""

import threading
from collections.abc import Callable, Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import read_posting
from propulse.domain.careers import FetchResult, FetchStatus, HealthSource, HealthStatus
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.postings import PostingRead
from propulse.domain.registry_proposals import (
    DeclarationAction,
    NewDeclaration,
    ProbeOutcome,
    Provenance,
    company_hash,
)
from propulse.domain.url_proposals import NO_SITEMAP_IN_ROBOTS, PASTED_URL
from propulse.pipeline.entry_sitemaps import SITEMAPS_EVENT
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.posting_url import PostingUrlReader, RunHook
from propulse.pipeline.registry import LiveRegistry
from propulse.pipeline.registry_proposals import RegistryProposals
from propulse.pipeline.url_proposals import (
    ACCEPTED_EVENT,
    BOARD_PROPOSED_EVENT,
    READ_FAILED_EVENT,
    UrlProposals,
)
from propulse.ports.errors import (
    ApplyUrlUndeclared,
    EmployerAlreadyDeclared,
    OfferNotFound,
    StoreUnavailable,
    UrlNotProposable,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.registry import MemoryEmployerRegistry
from tests.fixtures.resolution import (
    THALES,
    FakeFetcher,
    MemoryCareersHealth,
    MemoryPostingMatches,
)
from tests.unit.adapters.careers.readers import FIXTURES, FakeRun

POSTINGS = FIXTURES / "postings"
SECRET = b"\x07" * 32
NONCE = UUID(int=86)
TOTAL_HOST = "jobs.totalenergies.com"
TOTAL_URL = f"https://{TOTAL_HOST}/fr_FR/careers/JobDetail/Architecte-Solution/71234"
TOTAL_URL_2 = f"https://{TOTAL_HOST}/fr_FR/careers/JobDetail/Data-Architect/71299"
TOTAL_SITEMAP = f"https://{TOTAL_HOST}/sitemap_jobs.xml"
WORKDAY_HOST = "hermes.wd3.myworkdayjobs.com"
WORKDAY_URL = f"https://{WORKDAY_HOST}/fr-FR/Hermes_Careers/job/Paris/Architecte-IA_R1"
WORKDAY_API = f"https://{WORKDAY_HOST}/wday/cxs/hermes/Hermes_Careers/job/Paris/Architecte-IA_R1"
LEVER_URL = "https://jobs.lever.co/acme/5b1f0e2a-0000-4000-8000-000000000001"
LEVER_API = "https://api.lever.co/v0/postings/acme/5b1f0e2a-0000-4000-8000-000000000001"


def posting(name: str) -> bytes:
    return (POSTINGS / name).read_bytes()


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The URL proposals over an in-memory store, one digest Offer and a scripted run."""

    def __init__(
        self,
        company: str = "TotalEnergies",
        pages: dict[str, FetchResult | bytes] | None = None,
        sitemaps: dict[str, tuple[str, ...] | None] | None = None,
        file: EmployerRegistry | None = None,
    ) -> None:
        self.store = MemoryEmployerRegistry()
        self.live = LiveRegistry(file or EmployerRegistry((THALES,)), self.store, lambda: SECRET)
        self.offers = MemoryOffers()
        self.offer = self.add_offer(company, "4242")
        self.run = FakeRun(pages=dict(pages or {}), sitemaps=dict(sitemaps or {}))
        self.fetcher = FakeFetcher(self.run)
        self.reader = PostingUrlReader(
            self.live.current, self.fetcher, read_posting, new_nonce=lambda: NONCE
        )
        self.health = MemoryCareersHealth()
        self.requeued: list[Callable[[str], bool]] = []
        self.manual = ManualOfferService(
            self.offers, read_url=self.read_url, on_url_read=self.on_url_read
        )
        self.urls = UrlProposals(
            self.store,
            self.live.merged,
            self.live.strict,
            self.manual.get,
            secret=lambda: SECRET,
            health=self.health,
            read=self.read_entry,
            hydrate=self.manual.hydrate_read,
            observe=self.reader.observe,
            invalidate=self.live.invalidate,
            requeue=self.requeue,
        )

    def add_offer(self, company: str, native_id: str) -> Offer:
        return self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id=native_id,
                title=f"Architecte Solution {native_id}",
                company=company,
                location="Paris",
                listing_url=f"https://www.linkedin.com/jobs/view/{native_id}",
                snippet="Architecte Solution · Paris",
            ),
            hydration="snippet_only",
            description=None,
        ).offer

    def read_url(self, offer_id: UUID, url: str) -> PostingRead:
        return self.reader.read(offer_id, url, before=self.urls.observer_for(url))

    def on_url_read(self, offer: Offer, url: str) -> None:
        self.urls.propose_board(offer, url)

    def read_entry(self, offer_id: UUID, entry: Employer, url: str, hook: RunHook) -> PostingRead:
        return self.reader.read_entry(offer_id, entry, url, before=hook)

    def requeue(self, only: Callable[[str], bool]) -> int:
        self.requeued.append(only)
        return sum(1 for offer in self.offers.list() if only(offer.company))

    def current(self, offer: Offer | None = None) -> Offer:
        return self.manual.get((offer or self.offer).id)


# ----------------------------------------------------------------- nothing before acceptance


def test_an_undeclared_host_is_proposed_and_nothing_reaches_it(sink: RecordingSink) -> None:
    rig = Rig()

    with pytest.raises(ApplyUrlUndeclared):
        rig.manual.hydrate(rig.offer.id, text="", apply_url=TOTAL_URL)
    view = rig.urls.preview(rig.offer.display_no, TOTAL_URL)

    assert (view.employer, view.kind, view.host) == ("TotalEnergies", AtsKind.GENERIC, TOTAL_HOST)
    assert view.reads_now
    assert rig.fetcher.keys == []  # no run opened: zero requests to any host
    assert rig.run.reads == [] and rig.run.robots_asked == []
    assert TOTAL_HOST not in rig.live.current().permitted_hosts
    assert rig.store.stored_declarations == []


def test_a_workday_url_proposes_its_host_tenant_and_site() -> None:
    rig = Rig(company="Hermès")

    view = rig.urls.preview(rig.offer.id, WORKDAY_URL)

    assert (view.kind, view.host, view.tenant, view.site) == (
        AtsKind.WORKDAY,
        WORKDAY_HOST,
        "hermes",
        "Hermes_Careers",
    )
    assert view.employer == "Hermès"
    assert rig.fetcher.keys == []


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (
            "https://www.linkedin.com/jobs/view/4012345678",
            "linkedin.com is a job board ProPulse never reads: nothing to declare",
        ),
        (
            "https://fr.indeed.com/viewjob?jk=1",
            "indeed.com is a job board ProPulse never reads: nothing to declare",
        ),
        ("https://10.0.0.8/job/1", "this link's host is not a public host name"),
        ("http://jobs.totalenergies.com/x", "this link is not an https link on port 443"),
        (
            "https://jobs.smartrecruiters.com/Acme/7434",
            "jobs.smartrecruiters.com is SmartRecruiters, a job platform shared by many",
        ),
        (
            "https://api.lever.co/v1/other",
            "api.lever.co is a public job-board API, not an employer's site",
        ),
        ("https://jobs.lever.co/acme", "jobs.lever.co names no posting in this link"),
        ("https://" + "x" * 2050 + ".com/", "this link is too long"),
        ("https://acme.wd5.myworkdayjobs.com/job/X_1", "acme.wd5.myworkdayjobs.com is Workday"),
    ],
)
def test_linkedin_job_boards_and_private_hosts_are_refused_by_name(url: str, message: str) -> None:
    rig = Rig()

    for decide in (rig.urls.preview, rig.urls.accept):
        with pytest.raises(UrlNotProposable) as raised:
            decide(rig.offer.id, url)
        assert str(raised.value).startswith(message)
        assert "x" * 50 not in str(raised.value)  # a pasted token is never echoed

    assert rig.store.stored_declarations == []
    assert rig.fetcher.keys == []


def test_a_company_declared_in_the_file_proposes_nothing() -> None:
    rig = Rig(company="Thales Group")

    with pytest.raises(EmployerAlreadyDeclared):
        rig.urls.preview(rig.offer.id, TOTAL_URL)
    with pytest.raises(EmployerAlreadyDeclared):
        rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert rig.store.stored_declarations == []
    assert rig.fetcher.keys == []


def test_an_unknown_offer_is_not_found_and_writes_nothing() -> None:
    rig = Rig()

    with pytest.raises(OfferNotFound):
        rig.urls.accept(999, TOTAL_URL)

    assert rig.store.stored_declarations == []


def test_a_store_that_cannot_be_read_writes_nothing() -> None:
    rig = Rig()
    rig.store.fail = StoreUnavailable("down")

    with pytest.raises(StoreUnavailable):
        rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert rig.store.stored_declarations == []
    assert rig.fetcher.keys == []


# ---------------------------------------------------------------- declared, then read at once


def test_declare_and_read_declares_with_provenance_url_and_reads_the_posting(
    sink: RecordingSink,
) -> None:
    rig = Rig(
        pages={TOTAL_URL: posting("phenom_job.html")},
        sitemaps={TOTAL_HOST: (TOTAL_SITEMAP, "https://cdn.other.example/sitemap.xml")},
    )
    other = rig.add_offer("TotalEnergies", "4343")

    done = rig.urls.accept(rig.offer.display_no, TOTAL_URL)

    (declaration,) = rig.store.stored_declarations
    assert declaration.action is DeclarationAction.ACCEPTED
    assert declaration.provenance is Provenance.URL
    assert declaration.entry == Employer(
        name="TotalEnergies", aliases=("TotalEnergies",), kind=AtsKind.GENERIC, host=TOTAL_HOST
    )
    assert declaration.evidence[0].offer_id == rig.offer.id
    assert declaration.evidence[0].url == TOTAL_URL
    # Read at once, through the generic reader, robots.txt first: driven.
    assert rig.run.robots_asked == [TOTAL_HOST]
    assert rig.run.reads == [TOTAL_URL]
    assert done.confirmed is not None
    assert rig.current().hydration == "driven"
    assert rig.current().apply_url is not None
    # Its Sitemap: lines on its own host are recorded: later digest offers resolve.
    assert rig.store.recorded_sitemaps == [(declaration.id, TOTAL_HOST, (TOTAL_SITEMAP,))]
    assert done.found is not None and done.found.sitemaps == (TOTAL_SITEMAP,)
    assert not done.found.degraded
    entry = rig.live.current().employer_for("TotalEnergies")
    assert entry is not None and entry.sitemaps == (TOTAL_SITEMAP,)
    assert rig.live.current().permitted_hosts >= {TOTAL_HOST}
    assert "cdn.other.example" not in rig.live.current().permitted_hosts
    assert [(r.status, r.cause) for r in rig.health.rows] == [(HealthStatus.OK, None)]
    # That employer's offers are queued at once.
    assert done.queued == 2
    assert rig.requeued[0]("TotalEnergies") and not rig.requeued[0]("Thales")
    assert other.id != rig.offer.id
    [accepted] = sink.by_event(ACCEPTED_EVENT)
    assert accepted.payload["provenance"] == "url"
    assert accepted.payload["company"] == company_hash("TotalEnergies", SECRET)
    assert "TotalEnergies" not in repr(accepted.payload)
    assert TOTAL_HOST not in repr(accepted.payload)


def test_a_generic_entry_without_sitemap_is_degraded_and_the_paste_stays(
    sink: RecordingSink,
) -> None:
    rig = Rig(pages={TOTAL_URL: posting("phenom_job.html")}, sitemaps={TOTAL_HOST: ()})

    done = rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert done.found is not None and done.found.degraded
    assert done.found.sitemaps == ()
    [observation] = rig.health.rows
    assert (observation.employer, observation.source, observation.status) == (
        "TotalEnergies",
        HealthSource.SITEMAP,
        HealthStatus.DEGRADED,
    )
    assert observation.cause == NO_SITEMAP_IN_ROBOTS
    entry = rig.live.current().employer_for("TotalEnergies")
    assert entry is not None and entry.sitemaps == ()  # resolves nothing until one is found
    [recorded] = sink.by_event(SITEMAPS_EVENT)
    assert (recorded.status, recorded.payload["cause"]) == ("degraded", NO_SITEMAP_IN_ROBOTS)


def test_a_later_paste_on_the_host_records_a_sitemap_found_since() -> None:
    rig = Rig(
        pages={TOTAL_URL: posting("phenom_job.html"), TOTAL_URL_2: posting("graph_job.html")},
        sitemaps={TOTAL_HOST: ()},
    )
    rig.urls.accept(rig.offer.id, TOTAL_URL)
    second = rig.add_offer("TotalEnergies", "4444")
    rig.run.sitemaps[TOTAL_HOST] = (TOTAL_SITEMAP,)

    rig.manual.hydrate(second.id, text="", apply_url=TOTAL_URL_2)

    assert rig.current(second).hydration == "driven"
    assert [r.status for r in rig.health.rows] == [HealthStatus.DEGRADED, HealthStatus.OK]
    entry = rig.live.current().employer_for("TotalEnergies")
    assert entry is not None and entry.sitemaps == (TOTAL_SITEMAP,)
    # Found: the next paste records nothing more.
    third = rig.add_offer("TotalEnergies", "4545")
    rig.manual.hydrate(third.id, text="", apply_url=TOTAL_URL_2)
    assert len(rig.store.recorded_sitemaps) == 2


def test_a_workday_entry_is_read_through_its_cxs_json_and_never_degraded() -> None:
    rig = Rig(
        company="Hermès",
        pages={WORKDAY_API: posting("workday_job.json")},
        sitemaps={WORKDAY_HOST: ()},
    )

    done = rig.urls.accept(rig.offer.id, WORKDAY_URL)

    (declaration,) = rig.store.stored_declarations
    assert declaration.entry == Employer(
        name="Hermès",
        aliases=("Hermès",),
        kind=AtsKind.WORKDAY,
        host=WORKDAY_HOST,
        tenant="hermes",
        sites=("Hermes_Careers",),
    )
    assert rig.run.reads == [WORKDAY_API]
    assert done.confirmed is not None and rig.current().hydration == "driven"
    assert done.found is not None and not done.found.degraded
    assert rig.health.rows == []


def test_a_read_that_fails_keeps_the_entry_declared_and_the_paste_offered(
    sink: RecordingSink,
) -> None:
    rig = Rig(
        pages={TOTAL_URL: FetchResult(TOTAL_URL, FetchStatus.ROBOTS_DISALLOWED)},
        sitemaps={TOTAL_HOST: (TOTAL_SITEMAP,)},
    )

    done = rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert done.confirmed is None
    assert rig.current().hydration == "snippet_only"
    assert len(rig.store.stored_declarations) == 1
    assert sink.by_event(READ_FAILED_EVENT)[0].status == "failed"


@pytest.mark.parametrize("cause", ["robots_unavailable", "robots_crawl_delay_too_long"])
def test_robots_unreadable_records_nothing_and_is_degraded_with_its_cause(cause: str) -> None:
    rig = Rig(pages={TOTAL_URL: posting("phenom_job.html")}, sitemaps={TOTAL_HOST: cause})

    done = rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert done.found is not None and done.found.sitemaps is None
    assert (done.found.degraded, done.found.cause) == (True, cause)
    assert rig.store.recorded_sitemaps == []
    assert [(r.status, r.cause) for r in rig.health.rows] == [(HealthStatus.DEGRADED, cause)]


def test_an_unchanged_record_writes_no_row_and_observes_nothing() -> None:
    rig = Rig(
        pages={TOTAL_URL: posting("phenom_job.html"), TOTAL_URL_2: posting("graph_job.html")},
        sitemaps={TOTAL_HOST: ()},
    )
    rig.urls.accept(rig.offer.id, TOTAL_URL)
    second = rig.add_offer("TotalEnergies", "4747")

    rig.manual.hydrate(second.id, text="", apply_url=TOTAL_URL_2)

    assert len(rig.store.recorded_sitemaps) == 1
    assert len(rig.health.rows) == 1


def test_an_offer_hydrated_meanwhile_is_confirmed_and_left_as_it_is() -> None:
    rig = Rig(
        pages={TOTAL_URL: posting("phenom_job.html")}, sitemaps={TOTAL_HOST: (TOTAL_SITEMAP,)}
    )
    rig.manual.hydrate(rig.offer.id, text="Pasted by hand meanwhile.", apply_url=None)

    done = rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert done.confirmed is not None
    assert rig.current().hydration == "pasted"
    assert rig.current().description == "Pasted by hand meanwhile."
    assert rig.run.reads == []  # no posting read over his text
    assert rig.run.robots_asked == [TOTAL_HOST]  # the first contact is still recorded
    assert done.found is not None and done.found.sitemaps == (TOTAL_SITEMAP,)


def test_accepting_reverses_an_exclusion_and_says_so(sink: RecordingSink) -> None:
    rig = Rig(pages={TOTAL_URL: posting("phenom_job.html")}, sitemaps={TOTAL_HOST: ()})
    rig.store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.EXCLUDED, provenance=Provenance.PROBE, company="TotalEnergies"
        )
    )

    assert rig.urls.preview(rig.offer.id, TOTAL_URL).reverses == "excluded"
    done = rig.urls.accept(rig.offer.id, TOTAL_URL)

    assert done.reverses == "excluded"
    [accepted] = sink.by_event(ACCEPTED_EVENT)
    assert accepted.payload["reverses"] == "excluded"


def test_a_unicode_url_is_declared_and_read_in_ascii() -> None:
    host = "xn--socit-gnrale-eebbcb.fr"
    ascii_url = f"https://{host}/offres/42"
    rig = Rig(
        company="Société Générale",
        pages={ascii_url: posting("phenom_job.html")},
        sitemaps={host: (f"https://{host}/sitemap.xml",)},
    )

    done = rig.urls.accept(rig.offer.id, "https://Société-Générale.fr/offres/42")

    (declaration,) = rig.store.stored_declarations
    assert declaration.entry is not None and declaration.entry.host == host
    assert declaration.evidence[0].url == ascii_url
    assert rig.run.reads == [ascii_url]
    assert rig.run.robots_asked == [host]
    assert done.confirmed is not None
    assert rig.store.recorded_sitemaps == [(declaration.id, host, (f"https://{host}/sitemap.xml",))]
    entry = rig.live.current().employer_for("Société Générale")
    assert entry is not None and entry.sitemaps == (f"https://{host}/sitemap.xml",)


def test_both_services_share_one_decision_lock() -> None:
    rig = Rig()
    lock = threading.Lock()
    urls = UrlProposals(
        rig.store,
        rig.live.merged,
        rig.live.strict,
        rig.manual.get,
        secret=lambda: SECRET,
        health=rig.health,
        read=rig.read_entry,
        hydrate=rig.manual.hydrate_read,
        lock=lock,
    )

    with lock:  # a decision of the probed proposals in flight
        done = threading.Event()
        worker = threading.Thread(target=lambda: (urls.accept(rig.offer.id, TOTAL_URL), done.set()))
        worker.start()
        assert not done.wait(0.2)  # the URL acceptance waits for it
    worker.join(5)
    assert len(rig.store.stored_declarations) == 1


def test_a_second_acceptance_of_the_same_host_is_refused() -> None:
    rig = Rig(pages={TOTAL_URL: posting("phenom_job.html")}, sitemaps={TOTAL_HOST: ()})
    rig.urls.accept(rig.offer.id, TOTAL_URL)
    other = rig.add_offer("Total Energies SE", "5151")

    with pytest.raises(EmployerAlreadyDeclared):
        rig.urls.accept(other.id, TOTAL_URL_2)

    assert len(rig.store.stored_declarations) == 1


# --------------------------------------------------------------- a pasted public board URL


def test_a_pasted_board_url_also_proposes_its_board_without_another_request(
    sink: RecordingSink,
) -> None:
    rig = Rig(company="Acme Robotics", pages={LEVER_API: posting("lever_posting.json")})

    rig.manual.hydrate(rig.offer.id, text="", apply_url=LEVER_URL)

    assert rig.current().hydration == "driven"
    assert rig.run.reads == [LEVER_API]  # the read alone: the proposal sent nothing
    (probe,) = rig.store.stored_probes
    assert (probe.company, probe.kind, probe.slug) == ("Acme Robotics", AtsKind.LEVER, "acme")
    assert (probe.outcome, probe.cause) == (ProbeOutcome.PROPOSED, PASTED_URL)
    assert probe.matches[0].offer_id == rig.offer.id
    assert sink.by_event(BOARD_PROPOSED_EVENT)[0].payload["kind"] == "lever"
    proposals = RegistryProposals(
        rig.store,
        rig.live.merged,
        rig.live.strict,
        rig.offers.list,
        rig.manual.get,
        decisions=MemoryPostingMatches(),
        secret=lambda: SECRET,
        invalidate=rig.live.invalidate,
    )
    (shown,) = proposals.state().proposals
    assert (shown.employer, shown.board, shown.provenance) == (
        "Acme Robotics",
        "jobs.lever.co/acme",
        Provenance.URL,
    )
    accepted = proposals.accept(shown.id)
    assert accepted.entry.provenance is Provenance.URL
    assert rig.live.current().employer_for("Acme Robotics") is not None


def test_a_board_already_proposed_or_declared_is_not_proposed_again() -> None:
    declared = EmployerRegistry(
        (Employer(name="Acme", aliases=("Acme",), kind=AtsKind.LEVER, board="acme"),)
    )
    rig = Rig(company="Acme Robotics", pages={LEVER_API: posting("lever_posting.json")})
    rig.manual.hydrate(rig.offer.id, text="", apply_url=LEVER_URL)
    again = rig.add_offer("Acme Robotics", "6161")

    rig.manual.hydrate(again.id, text="", apply_url=LEVER_URL)

    assert len(rig.store.stored_probes) == 1
    file_rig = Rig(
        company="Acme Robotics", pages={LEVER_API: posting("lever_posting.json")}, file=declared
    )
    file_rig.manual.hydrate(file_rig.offer.id, text="", apply_url=LEVER_URL)
    assert file_rig.store.stored_probes == []
