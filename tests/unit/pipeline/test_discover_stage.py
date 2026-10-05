"""The discover stage: statuses, counts, deduplication, hand-over and what it emits (story 2.3)."""

import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import pytest

from propulse import observability
from propulse.adapters.mailbox.linkedin_digest import LinkedInDigestParser
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.watcher import (
    FETCH_COMPLETED,
    FORMAT_CHANGED_ZERO,
    SINCE_OUT_OF_RANGE,
    MailboxFetch,
    ParsedDigest,
    RunSnapshot,
    WatcherRun,
)
from propulse.pipeline.stages.discover import (
    BUSY_MESSAGE,
    CHROME_REFUSED_EVENT,
    ENQUEUE_FAILED_EVENT,
    FORMAT_CHANGED_EVENT,
    RUN_EVENT,
    UNAUTHENTICATED_EVENT,
    DiscoverStage,
)
from propulse.ports.errors import (
    MailboxAuthFailed,
    MailboxConfigRejected,
    MailboxUnavailable,
    StoreError,
    WatcherBusy,
    WatcherSinceInvalid,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.unit.adapters.mailbox.fake_imap import fixture

SENDERS = ("jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com")
NOW = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)
TOKEN_MARKERS = ("otpToken", "midToken", "trackingId", "REDACTED")


class FakeMailbox:
    """Returns fixed messages, or raises; records every ``since`` it was asked for."""

    def __init__(
        self,
        messages: list[bytes] | None = None,
        *,
        error: Exception | None = None,
        oversize: int = 0,
        beyond_cap: int = 0,
    ) -> None:
        self.messages = messages or []
        self.error = error
        self.oversize = oversize
        self.beyond_cap = beyond_cap
        self.configured = True
        self.since: list[date] = []

    def is_configured(self) -> bool:
        return self.configured

    def fetch(self, since: date) -> MailboxFetch:
        self.since.append(since)
        if self.error is not None:
            raise self.error
        return MailboxFetch(
            messages=tuple(self.messages), oversize=self.oversize, beyond_cap=self.beyond_cap
        )


class MemoryRuns:
    """An in-memory ``watcher_runs`` table."""

    def __init__(self) -> None:
        self.runs: list[WatcherRun] = []

    def record(self, run: WatcherRun) -> None:
        self.runs.append(run)

    def latest(self) -> WatcherRun | None:
        return self.runs[-1] if self.runs else None

    def last_success(self) -> WatcherRun | None:
        return next((run for run in reversed(self.runs) if run.status == "ok"), None)

    def snapshot(self) -> RunSnapshot:
        settled = next((run for run in reversed(self.runs) if run.status != "interrupted"), None)
        return RunSnapshot(self.latest(), self.last_success(), settled)

    def last_fetched(self) -> WatcherRun | None:
        return next((run for run in reversed(self.runs) if run.status in FETCH_COMPLETED), None)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def offers() -> MemoryOffers:
    return MemoryOffers()


@pytest.fixture
def runs() -> MemoryRuns:
    return MemoryRuns()


def _stage(
    mailbox: FakeMailbox,
    offers: MemoryOffers,
    runs: MemoryRuns,
    *,
    queued: list[Offer] | None = None,
    clock: Clock | None = None,
) -> DiscoverStage:
    return DiscoverStage(
        mailbox,
        LinkedInDigestParser(SENDERS),
        offers,
        runs,
        first_run_days=14,
        on_created=(queued.append if queued is not None else lambda offer: None),
        clock=clock or Clock(),
    )


def test_an_alert_digest_becomes_snippet_only_offers_queued_for_scoring(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    queued: list[Offer] = []
    mailbox = FakeMailbox([fixture("alert_fr_digest_a.eml")])

    run = _stage(mailbox, offers, runs, queued=queued).run("schedule")

    assert (run.status, run.trigger, run.error_kind) == ("ok", "schedule", None)
    assert (run.messages, run.cards, run.created, run.duplicates, run.unparsed) == (1, 6, 6, 0, 0)
    assert len(offers.offers) == 6
    assert all(offer.hydration == "snippet_only" for offer in offers.offers)
    assert all(offer.description is None for offer in offers.offers)
    assert all(offer.source == "linkedin" for offer in offers.offers)
    assert [offer.id for offer in queued] == [offer.id for offer in offers.offers]
    assert runs.runs == [run]
    [event] = sink.by_event(RUN_EVENT)
    assert event.component.value == "watcher"
    assert event.status == "ok"
    assert event.payload["created"] == 6
    assert event.payload["trigger"] == "schedule"


def test_the_first_run_reads_fourteen_days_back_then_from_the_day_before_the_last_success(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    clock = Clock()
    mailbox = FakeMailbox([])
    stage = _stage(mailbox, offers, runs, clock=clock)

    stage.run("schedule")
    clock.now = NOW + timedelta(days=2)
    stage.run("schedule")

    assert mailbox.since == [date(2026, 9, 10), date(2026, 9, 23)]


def test_a_second_run_creates_nothing_and_counts_duplicates(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    queued: list[Offer] = []
    mailbox = FakeMailbox([fixture("alert_fr_digest_a.eml"), fixture("similar_fr_digest.eml")])
    stage = _stage(mailbox, offers, runs, queued=queued)

    first = stage.run("schedule")
    second = stage.run("manual")

    assert (first.cards, first.created) == (16, 16)
    assert (second.cards, second.created, second.duplicates) == (16, 0, 16)
    assert len(offers.offers) == 16
    assert len(queued) == 16


def test_a_manual_offer_with_the_same_company_title_and_location_is_not_duplicated(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    manual = RawOffer(
        source=MANUAL_SOURCE,
        native_id="https://jobs.example.test/nordlys/1",
        title="Architecte plateforme donnees H/F",
        company="NORDLYS CONSEIL",
        location="Ville de Paris",
        listing_url="https://jobs.example.test/nordlys/1",
        snippet="text",
    )
    offers.add(manual, hydration="pasted", description="text")

    run = _stage(FakeMailbox([fixture("alert_fr_digest_a.eml")]), offers, runs).run("manual")

    assert (run.created, run.duplicates) == (5, 1)
    assert offers.offers[0].source == MANUAL_SOURCE


def test_a_changed_layout_is_reported_loudly_never_as_an_empty_run(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    run = _stage(FakeMailbox([fixture("changed_layout.eml")]), offers, runs).run("schedule")

    assert (run.status, run.error_kind, run.messages, run.created) == (
        "format_changed",
        "format_changed",
        1,
        0,
    )
    [event] = sink.by_event(FORMAT_CHANGED_EVENT)
    assert event.level == "error"
    assert event.payload["message"] == FORMAT_CHANGED_ZERO
    assert event.input_hash is not None
    assert sink.by_event(RUN_EVENT)[0].level == "warning"


def test_the_readable_cards_of_a_changed_digest_are_kept(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    messages = [fixture("alert_en.eml"), fixture("changed_layout.eml")]

    run = _stage(FakeMailbox(messages), offers, runs).run("schedule")

    assert run.status == "format_changed"
    assert (run.messages, run.cards, run.created) == (2, 2, 2)


def test_a_message_from_another_sender_is_not_counted(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    run = _stage(FakeMailbox([fixture("not_linkedin.eml")]), offers, runs).run("schedule")

    assert (run.status, run.messages, run.cards) == ("ok", 0, 0)


def test_without_credentials_the_run_is_unconfigured_and_connects_nowhere(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([fixture("alert_en.eml")])
    mailbox.configured = False

    run = _stage(mailbox, offers, runs).run("schedule")

    assert (run.status, run.error_kind) == ("unconfigured", None)
    assert mailbox.since == []
    assert sink.by_event(RUN_EVENT)[0].level == "info"


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (MailboxUnavailable("the mailbox could not be reached"), "degraded_unreachable"),
        (MailboxAuthFailed("the mailbox refused the login"), "degraded_auth"),
        (MailboxConfigRejected("the mailbox refused a command"), "degraded_config"),
    ],
)
def test_a_mailbox_failure_is_a_degraded_run_not_a_raise(
    sink: RecordingSink,
    offers: MemoryOffers,
    runs: MemoryRuns,
    error: Exception,
    status: str,
) -> None:
    run = _stage(FakeMailbox(error=error), offers, runs).run("schedule")

    assert run.status == status
    assert run.error_kind == type(error).__name__
    assert runs.runs == [run]
    assert sink.by_event(RUN_EVENT)[0].level == "warning"


def test_a_degraded_run_is_not_a_success_for_the_next_since(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox(error=MailboxUnavailable("down"))
    stage = _stage(mailbox, offers, runs)

    stage.run("schedule")
    stage.run("schedule")

    assert mailbox.since == [date(2026, 9, 10), date(2026, 9, 10)]


def test_a_failing_hand_over_is_emitted_and_the_run_goes_on(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    def refuse(offer: Offer) -> None:
        raise RuntimeError("queue closed")

    stage = DiscoverStage(
        FakeMailbox([fixture("alert_en.eml")]),
        LinkedInDigestParser(SENDERS),
        offers,
        runs,
        first_run_days=14,
        on_created=refuse,
        clock=Clock(),
    )

    run = stage.run("manual")

    assert (run.status, run.created) == ("ok", 2)
    failures = sink.by_event(ENQUEUE_FAILED_EVENT)
    assert len(failures) == 2
    assert failures[0].payload == {"error_type": "RuntimeError"}


def test_a_store_failure_records_a_failed_run_with_the_counts_then_raises(
    sink: RecordingSink, runs: MemoryRuns
) -> None:
    class FailingOffers(MemoryOffers):
        def add(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            if len(self.offers) == 1:
                raise StoreError("the store failed to write the Offer")
            return super().add(*args, **kwargs)  # type: ignore[arg-type]

    stage = _stage(FakeMailbox([fixture("alert_en.eml")]), FailingOffers(), runs)

    with pytest.raises(StoreError):
        stage.run("schedule")
    [run] = runs.runs
    assert (run.status, run.error_kind, run.messages, run.cards, run.created) == (
        "failed",
        "StoreError",
        1,
        2,
        1,
    )
    assert sink.by_event(RUN_EVENT)[0].status == "failed"


def test_a_failed_run_that_cannot_be_recorded_still_raises_the_store_error(
    offers: MemoryOffers,
) -> None:
    class DeadRuns(MemoryRuns):
        def record(self, run: WatcherRun) -> None:
            raise StoreError("the store is gone")

        def last_fetched(self) -> WatcherRun | None:
            raise StoreError("the store is gone")

    with pytest.raises(StoreError) as raised:
        _stage(FakeMailbox([]), offers, DeadRuns()).run("schedule")
    assert "could not be recorded" in " ".join(raised.value.__notes__)


def test_a_parser_failure_on_one_message_is_counted_and_the_others_read(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    parser = LinkedInDigestParser(SENDERS)
    broken = b"broken message"

    def parse(raw: bytes) -> object:
        if raw == broken:
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "bad")
        return parser(raw)

    stage = DiscoverStage(
        FakeMailbox([broken, fixture("alert_en.eml")]),
        parse,  # type: ignore[arg-type]
        offers,
        runs,
        first_run_days=14,
        clock=Clock(),
    )

    run = stage.run("schedule")

    assert (run.status, run.messages, run.unparsed, run.created) == ("format_changed", 2, 1, 2)
    [event] = sink.by_event(FORMAT_CHANGED_EVENT)
    assert event.payload["error_type"] == "UnicodeDecodeError"


def test_a_notice_from_an_allowed_sender_is_ignored_not_a_format_change(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    messages = [fixture("notice_jobs_noreply.eml"), fixture("alert_en.eml")]

    run = _stage(FakeMailbox(messages), offers, runs).run("schedule")

    assert (run.status, run.messages, run.ignored, run.created) == ("ok", 1, 1, 2)


def test_an_unauthenticated_alert_is_ignored_and_reported(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    run = _stage(FakeMailbox([fixture("spoofed_alert.eml")]), offers, runs).run("schedule")

    assert (run.status, run.ignored, run.cards) == ("ok", 1, 0)
    assert offers.offers == []
    [event] = sink.by_event(UNAUTHENTICATED_EVENT)
    assert event.level == "warning"
    assert event.input_hash is not None
    assert event.payload == {}


def test_oversize_mail_is_ignored_and_the_cap_is_in_the_event(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([fixture("alert_en.eml")], oversize=2, beyond_cap=5)

    run = _stage(mailbox, offers, runs).run("schedule")

    assert run.ignored == 2
    payload = sink.by_event(RUN_EVENT)[0].payload
    assert (payload["capped"], payload["beyond_cap"], payload["ignored"]) == (True, 5, 2)


def test_a_format_changed_run_advances_the_window(offers: MemoryOffers, runs: MemoryRuns) -> None:
    clock = Clock()
    mailbox = FakeMailbox([fixture("changed_layout.eml")])
    stage = _stage(mailbox, offers, runs, clock=clock)

    stage.run("schedule")
    clock.now = NOW + timedelta(days=2)
    stage.run("schedule")

    assert mailbox.since == [date(2026, 9, 10), date(2026, 9, 23)]
    assert stage.state().last_successful_pull is None  # still ok-only


def test_a_manual_run_is_refused_while_a_run_is_in_progress(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    entered = threading.Event()
    release = threading.Event()

    class SlowMailbox(FakeMailbox):
        def fetch(self, since: date) -> MailboxFetch:
            entered.set()
            release.wait(5)
            return MailboxFetch()

    stage = _stage(SlowMailbox(), offers, runs)
    scheduled = threading.Thread(target=stage.run, args=("schedule",))
    scheduled.start()
    assert entered.wait(5)
    try:
        with pytest.raises(WatcherBusy, match=BUSY_MESSAGE):
            stage.run("manual")
    finally:
        release.set()
        scheduled.join()
    assert len(runs.runs) == 1


def test_a_stop_request_ends_the_run_after_the_current_message(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    stage: DiscoverStage

    def stop_after_first(offer: Offer) -> None:
        stage.request_stop()

    stage = _stage(
        FakeMailbox([fixture("alert_en.eml"), fixture("alert_fr_variant.eml")]),
        offers,
        runs,
        queued=None,
    )
    stage._on_created = stop_after_first  # noqa: SLF001 - the hand-over is the stop's trigger

    run = stage.run("schedule")

    assert (run.status, run.error_kind, run.created) == ("interrupted", "Stopped", 2)
    assert stage.run("schedule").status == "interrupted"  # later runs stop at once


def test_an_interrupted_run_keeps_the_source_state_of_the_run_before_it(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    clock = Clock()
    stage = _stage(FakeMailbox([]), offers, runs, clock=clock)
    ok = stage.run("schedule")
    stage.request_stop()
    clock.now = NOW + timedelta(hours=12)

    interrupted = stage.run("schedule")

    state = stage.state()
    assert interrupted.status == "interrupted"
    assert (state.source_state, state.last_run) == ("ok", interrupted)
    assert state.last_successful_pull == ok.finished_at
    assert state.remedy is not None and "next run" in state.remedy
    assert runs.last_fetched() == ok  # the next run reads the same days again


def test_the_state_shows_the_attached_schedule(offers: MemoryOffers, runs: MemoryRuns) -> None:
    stage = _stage(FakeMailbox([]), offers, runs)
    fire = NOW + timedelta(hours=2)
    assert stage.state().schedule_running is False

    stage.attach_schedule(lambda: (True, fire))

    state = stage.state()
    assert (state.schedule_running, state.next_run) == (True, fire)


def test_no_offer_text_url_or_token_is_emitted(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    messages = [fixture(name) for name in ("alert_fr_digest_a.eml", "changed_layout.eml")]

    _stage(FakeMailbox(messages), offers, runs).run("schedule")

    emitted = sink.dumps() + capsys.readouterr().out
    for marker in (*TOKEN_MARKERS, "linkedin.com", "Nordlys", "Architecte"):
        assert marker not in emitted
    for offer in offers.offers:
        assert "?" not in offer.listing_url


def test_the_state_reads_the_runs(offers: MemoryOffers, runs: MemoryRuns) -> None:
    stage = _stage(FakeMailbox([]), offers, runs)
    assert stage.state().source_state == "never_run"

    run = stage.run("manual")

    state = stage.state()
    assert (state.source_state, state.last_run, state.last_successful_pull) == (
        "ok",
        run,
        run.finished_at,
    )


def test_runs_never_overlap(offers: MemoryOffers, runs: MemoryRuns) -> None:
    inside = 0
    most = 0
    lock = threading.Lock()

    class SlowMailbox(FakeMailbox):
        def fetch(self, since: date) -> MailboxFetch:
            nonlocal inside, most
            with lock:
                inside += 1
                most = max(most, inside)
            time.sleep(0.05)
            with lock:
                inside -= 1
            return MailboxFetch()

    stage = _stage(SlowMailbox(), offers, runs)
    threads = [threading.Thread(target=stage.run, args=("schedule",)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert most == 1
    assert len(runs.runs) == 3


# ------------------------------------------------ offending digests and the --since window (2.3a)

GMAIL_PASS = (
    "mx.google.com; dkim=pass header.i=@linkedin.com; "
    "dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=linkedin.com"
)
PARIS = ZoneInfo("Europe/Paris")


def _paris_stage(
    mailbox: FakeMailbox, offers: MemoryOffers, runs: MemoryRuns, clock: Clock
) -> DiscoverStage:
    return DiscoverStage(
        mailbox,
        LinkedInDigestParser(SENDERS),
        offers,
        runs,
        first_run_days=14,
        clock=clock,
        timezone=PARIS,
    )


def _two_line_digest() -> bytes:
    anchor = "Voir l’offre d’emploi : https://www.linkedin.com/comm/jobs/view/{}/?otpToken=SECRET"
    message = EmailMessage()
    message["Authentication-Results"] = GMAIL_PASS
    message["From"] = "LinkedIn <jobs-noreply@linkedin.com>"
    message["Subject"] = "Secret subject"
    message["Date"] = "Thu, 24 Sep 2026 13:38:27 +0000"
    message.set_content(
        f"Architecte A\nSociete A\nParis\n{anchor.format(901)}\n-----\n"
        f"Architecte B\nSociete B\n{anchor.format(902)}\n"
    )
    return message.as_bytes()


def test_a_two_line_card_names_its_digest_by_date(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    messages = [fixture("alert_en.eml"), _two_line_digest(), fixture("changed_layout.eml")]

    run = _stage(FakeMailbox(messages), offers, runs).run("manual")

    labels = (
        "format_changed digest 2026-09-24T13:38:27Z: 1 cards, 1 unparsed",
        "format_changed digest 2026-09-24T04:00:00Z: 0 cards, 0 unparsed",
    )
    assert (run.status, run.created, run.unparsed) == ("format_changed", 3, 1)
    assert tuple(digest.label for digest in run.offending_digests) == labels
    assert runs.runs[-1].offending_digests == run.offending_digests
    assert sink.by_event(RUN_EVENT)[0].payload["format_changed_digests"] == labels
    dates = [event.payload["digest_date"] for event in sink.by_event(FORMAT_CHANGED_EVENT)]
    assert dates == ["2026-09-24T13:38:27Z", "2026-09-24T04:00:00Z"]
    emitted = sink.dumps()
    for marker in ("Secret subject", "Architecte", "linkedin.com/comm", "SECRET"):
        assert marker not in emitted


def test_the_variant_fixture_is_format_changed_with_its_date(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    run = _stage(FakeMailbox([fixture("alert_fr_variant.eml")]), offers, runs).run("schedule")

    assert (run.status, run.created, run.unparsed) == ("format_changed", 1, 1)
    assert [digest.label for digest in run.offending_digests] == [
        "format_changed digest 2026-09-22T06:10:00Z: 1 cards, 1 unparsed"
    ]


def _failing_parser(raw: bytes) -> object:
    raise ValueError("boom")


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        (
            b"Date: Thu, 24 Sep 2026 13:38:27 +0000\r\nFrom: x\r\n\r\nbody",
            "format_changed digest 2026-09-24T13:38:27Z: 0 cards, 1 unparsed",
        ),
        (b"From: x\r\n\r\nbody", "format_changed digest unknown date: 0 cards, 1 unparsed"),
        (b"Date: not a date\r\n\r\n", "format_changed digest unknown date: 0 cards, 1 unparsed"),
    ],
)
def test_a_digest_the_parser_fails_on_is_listed_with_its_date_best_effort(
    raw: bytes, label: str, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    stage = DiscoverStage(
        FakeMailbox([raw]),
        _failing_parser,  # type: ignore[arg-type]
        offers,
        runs,
        first_run_days=14,
        clock=Clock(),
    )

    run = stage.run("schedule")

    assert [digest.label for digest in run.offending_digests] == [label]


def test_a_failed_run_keeps_its_partial_digest_lines(runs: MemoryRuns) -> None:
    class FailingOffers(MemoryOffers):
        def add(self, *args: object, **kwargs: object) -> object:  # type: ignore[override]
            if len(self.offers) == 1:
                raise StoreError("the store failed to write the Offer")
            return super().add(*args, **kwargs)  # type: ignore[arg-type]

    messages = [_two_line_digest(), fixture("alert_en.eml")]
    stage = _stage(FakeMailbox(messages), FailingOffers(), runs)

    with pytest.raises(StoreError):
        stage.run("schedule")
    [run] = runs.runs
    assert run.status == "failed"
    assert [digest.label for digest in run.offending_digests] == [
        "format_changed digest 2026-09-24T13:38:27Z: 1 cards, 1 unparsed"
    ]


def test_an_ok_run_names_no_digest(offers: MemoryOffers, runs: MemoryRuns) -> None:
    messages = [fixture("recommendation_fr_a.eml"), fixture("recommendation_fr_b.eml")]

    run = _stage(FakeMailbox(messages), offers, runs).run("schedule")

    assert (run.status, run.cards, run.created, run.duplicates) == ("ok", 10, 9, 1)
    assert run.offending_digests == ()


def test_an_earlier_since_widens_the_window_for_one_run(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([fixture("recommendation_fr_a.eml")])
    stage = _stage(mailbox, offers, runs)

    first = stage.run("manual")
    again = stage.run("manual", since=date(2026, 9, 11))
    after = stage.run("schedule")

    assert mailbox.since == [date(2026, 9, 10), date(2026, 9, 11), date(2026, 9, 23)]
    assert (first.created, again.created, again.duplicates) == (4, 0, 4)
    assert after.status == "ok"
    payloads = [event.payload for event in sink.by_event(RUN_EVENT)]
    assert [(p["since"], p["since_overridden"]) for p in payloads] == [
        ("2026-09-10", False),
        ("2026-09-11", True),
        ("2026-09-23", False),
    ]


def test_a_later_since_never_leaves_a_gap(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([])
    stage = _stage(mailbox, offers, runs)
    stage.run("schedule")  # the computed window is now 2026-09-23

    stage.run("manual", since=date(2026, 9, 24))

    assert mailbox.since == [date(2026, 9, 10), date(2026, 9, 23)]
    payload = sink.by_event(RUN_EVENT)[-1].payload
    assert (payload["since"], payload["since_overridden"]) == ("2026-09-23", False)


def test_an_unconfigured_run_reads_no_day(
    sink: RecordingSink, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([])
    mailbox.configured = False

    _stage(mailbox, offers, runs).run("manual", since=date(2026, 9, 11))

    payload = sink.by_event(RUN_EVENT)[0].payload
    assert (payload["since"], payload["since_overridden"]) == (None, False)


@pytest.mark.parametrize("since", [date(2026, 8, 24), date(2026, 9, 25)])
def test_a_since_out_of_range_is_refused_before_anything_runs(
    since: date, offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([fixture("alert_en.eml")])

    with pytest.raises(WatcherSinceInvalid, match=re.escape(SINCE_OUT_OF_RANGE)):
        _stage(mailbox, offers, runs).run("manual", since=since)
    assert (mailbox.since, runs.runs) == ([], [])


@pytest.mark.parametrize("since", [date(2026, 8, 25), date(2026, 9, 24)])
def test_since_accepts_the_bounds(since: date, offers: MemoryOffers, runs: MemoryRuns) -> None:
    mailbox = FakeMailbox([])

    _stage(mailbox, offers, runs).run("manual", since=since)

    assert mailbox.since == [min(since, date(2026, 9, 10))]


def test_since_is_checked_against_today_in_paris(offers: MemoryOffers, runs: MemoryRuns) -> None:
    clock = Clock()
    clock.now = datetime(2026, 9, 24, 22, 30, tzinfo=UTC)  # already 2026-09-25 in Paris
    mailbox = FakeMailbox([])
    stage = _paris_stage(mailbox, offers, runs, clock)

    stage.run("manual", since=date(2026, 9, 25))  # today in Paris, tomorrow in UTC
    with pytest.raises(WatcherSinceInvalid):
        stage.run("manual", since=date(2026, 8, 25))  # 31 days before today in Paris
    stage.run("manual", since=date(2026, 8, 26))

    assert len(runs.runs) == 2


def test_since_is_checked_again_on_the_run_s_own_start(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    readings = iter(
        [
            datetime(2026, 9, 24, 21, 59, tzinfo=UTC),  # 23:59 in Paris: 2026-08-25 is in range
            datetime(2026, 9, 24, 22, 1, tzinfo=UTC),  # 00:01 the next day: it no longer is
        ]
    )
    mailbox = FakeMailbox([])
    stage = DiscoverStage(
        mailbox,
        LinkedInDigestParser(SENDERS),
        offers,
        runs,
        first_run_days=14,
        clock=lambda: next(readings),
        timezone=PARIS,
    )

    with pytest.raises(WatcherSinceInvalid):
        stage.run("manual", since=date(2026, 8, 25))
    assert (mailbox.since, runs.runs) == ([], [])


def test_boot_catches_up_when_the_last_completed_fetch_is_missing_or_older_than_12_hours(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    clock = Clock()
    mailbox = FakeMailbox([])
    stage = _stage(mailbox, offers, runs, clock=clock)
    assert stage.needs_catch_up()  # never fetched

    stage.run("schedule")
    clock.now = NOW + timedelta(hours=11)
    assert not stage.needs_catch_up()

    mailbox.error = MailboxUnavailable("down")
    stage.run("schedule")  # degraded: not a completed fetch
    clock.now = NOW + timedelta(hours=12, minutes=1)
    assert stage.needs_catch_up()


def test_an_unconfigured_mailbox_asks_for_no_catch_up(
    offers: MemoryOffers, runs: MemoryRuns
) -> None:
    mailbox = FakeMailbox([])
    mailbox.configured = False

    assert not _stage(mailbox, offers, runs).needs_catch_up()


def test_a_store_that_cannot_be_read_asks_for_no_catch_up(offers: MemoryOffers) -> None:
    class DeadRuns(MemoryRuns):
        def last_fetched(self) -> WatcherRun | None:
            raise StoreError("down")

    assert not _stage(FakeMailbox([]), offers, DeadRuns()).needs_catch_up()


def _card(native_id: str, title: str, company: str) -> RawOffer:
    return RawOffer(
        source="linkedin",
        native_id=native_id,
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}/",
        snippet=f"{title} · {company} · Paris",
    )


def _parser_of(*cards: RawOffer) -> Callable[[bytes], ParsedDigest]:
    """Any parser, not the LinkedIn one: discover refuses chrome whatever produced it."""

    def parse(raw: bytes) -> ParsedDigest:
        return ParsedDigest(
            digest_hash="0123456789abcdef",
            cards=cards,
            sent_at=datetime(2026, 9, 25, 6, 0, tzinfo=UTC),
        )

    return parse


def _chrome_stage(
    parse: Callable[[bytes], ParsedDigest], offers: MemoryOffers, queued: list[Offer] | None = None
) -> DiscoverStage:
    return DiscoverStage(
        FakeMailbox([b"From: x\r\n\r\nbody"]),
        parse,
        offers,
        MemoryRuns(),
        first_run_days=14,
        on_created=(queued.append if queued is not None else lambda offer: None),
        clock=Clock(),
    )


@pytest.mark.parametrize(
    ("title", "company", "partial"),
    [
        ("Élargissez votre recherche", "Recommandations basées sur votre activité", False),
        ("ELARGISSEZ VOTRE RECHERCHE", "Societe A", True),
        ("Architecte B", "Recommandations basées sur votre activité.", True),
    ],
)
def test_a_chrome_card_from_any_parser_is_refused_counted_apart_and_traced(
    title: str, company: str, partial: bool, sink: RecordingSink, offers: MemoryOffers
) -> None:
    real = _card("4000000991", "Architecte A", "Societe A")
    chrome = _card("4000000992", title, company)
    queued: list[Offer] = []
    run = _chrome_stage(_parser_of(real, chrome), offers, queued).run("schedule")

    assert [offer.native_id for offer in offers.offers] == ["4000000991"]
    assert [offer.native_id for offer in queued] == ["4000000991"]
    assert (run.status, run.cards, run.created, run.unparsed) == ("ok", 1, 1, 0)
    assert run.offending_digests == ()
    assert sink.by_event(FORMAT_CHANGED_EVENT) == []
    [refused] = sink.by_event(CHROME_REFUSED_EVENT)
    assert (refused.level, refused.component.value) == ("info", "watcher")
    assert refused.input_hash == "0123456789abcdef"
    assert refused.payload == {"count": 1, "native_ids": ("4000000992",), "partial": (partial,)}
    [ran] = sink.by_event(RUN_EVENT)
    assert ran.payload["chrome_refused"] == 1


def test_a_digest_of_chrome_only_is_not_a_changed_format(
    sink: RecordingSink, offers: MemoryOffers
) -> None:
    chrome = _card("4000000993", "Élargissez votre recherche", "Recommended for you")

    run = _chrome_stage(_parser_of(chrome), offers).run("schedule")

    assert offers.offers == []
    assert (run.status, run.cards, run.created, run.unparsed) == ("ok", 0, 0, 0)
    assert sink.by_event(FORMAT_CHANGED_EVENT) == []
    [refused] = sink.by_event(CHROME_REFUSED_EVENT)
    assert refused.payload["native_ids"] == ("4000000993",)


def test_a_refused_card_names_no_url_and_no_text(sink: RecordingSink, offers: MemoryOffers) -> None:
    long_id = "https://example.test/jobs/1?token=abc"  # pragma: allowlist secret
    chrome = _card("4000000994", "Élargissez votre recherche", "Societe A").model_copy(
        update={"native_id": long_id}
    )

    _chrome_stage(_parser_of(chrome), offers).run("schedule")

    [refused] = sink.by_event(CHROME_REFUSED_EVENT)
    [traced] = refused.payload["native_ids"]
    assert isinstance(traced, str) and "token" not in traced and "/" not in traced
    assert "Élargissez" not in str(refused.payload)
