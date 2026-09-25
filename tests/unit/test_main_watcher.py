"""Story 2.3 end to end: the served app reads the mailbox into Offers; the ``watch`` CLI.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with the real parser and
the real IMAP client, whose connection goes to the in-memory fake server. Each scenario runs
inside ``serve``, while the audit sink is wired.
"""

import json
import shutil
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from propulse import composition
from propulse import main as entry
from propulse.adapters.store import AuditLogRow, OfferRow, StoreSessions, build_engine
from propulse.api import app as app_module
from propulse.api.offer_client import OfferClient
from propulse.api.watch_client import WatchClient
from propulse.config.settings import DB_FILE_NAME
from propulse.pipeline.scoring_worker import ScoringWorker
from tests.fixtures.cv.fakes import DOCX_FIXTURE, FakeGateway
from tests.unit.adapters.mailbox.fake_imap import (
    ALLOWED,
    PASSWORD,
    USER,
    FakeImapServer,
    fixture,
)

VALID_KEY = "0123456789abcdef" * 4
CLI_HEADERS = {"X-ProPulse-Client": "cli"}
ALERTS = "jobalerts-noreply@linkedin.com"
SIMILAR = "jobs-noreply@linkedin.com"
TOKEN_MARKERS = ("otpToken", "midToken", "trackingId", "REDACTED", "/comm/")

type Body = Callable[[FastAPI], None]


class Probe:
    def __call__(self, url: str, paths: Sequence[str]) -> bool:
        return True


class Serve:
    """Runs the body while the app is served, the audit sink still wired."""

    def __init__(self, body: Body) -> None:
        self.body = body

    def __call__(self, app: FastAPI) -> None:
        with TestClient(app, headers=CLI_HEADERS):
            self.body(app)


class Schedules:
    """Stands in for the APScheduler adapter: records what boot asked of it."""

    def __init__(self) -> None:
        self.built: list[dict[str, Any]] = []
        self.events: list[str] = []

    def factory(self, job: Callable[[], object], ready: Callable[[], bool], **options: Any) -> Any:  # noqa: ANN401
        self.built.append({"job": job, "ready": ready, **options})
        recorder = self

        class Scheduler:
            def start(self) -> None:
                recorder.events.append("start")

            def stop(self) -> None:
                recorder.events.append("stop")

            def status(self) -> tuple[bool, None]:
                return True, None

        return Scheduler()


@pytest.fixture
def server() -> FakeImapServer:
    fake = FakeImapServer()
    today = date.today()
    fake.add(fixture("alert_fr_digest_a.eml"), sender=ALERTS, received=today)
    fake.add(fixture("similar_fr_digest.eml"), sender=SIMILAR, received=today)
    fake.add(fixture("not_linkedin.eml"), sender="newsletter@example.test", received=today)
    return fake


@pytest.fixture
def schedules(monkeypatch: pytest.MonkeyPatch) -> Schedules:
    recorded = Schedules()
    monkeypatch.setattr(composition, "WatcherScheduler", recorded.factory)
    return recorded


@pytest.fixture
def data_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    server: FakeImapServer,
    schedules: Schedules,
) -> Path:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: FakeGateway())
    monkeypatch.setattr(ScoringWorker, "start", lambda self, ready=None: None)
    monkeypatch.setattr(composition, "tls_connect", lambda host, port: server.connect)
    (tmp_path / "inbox").mkdir()
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")  # the gate goes green
    return tmp_path


@pytest.fixture(autouse=True)
def worker_stops(monkeypatch: pytest.MonkeyPatch, schedules: Schedules) -> None:
    real_stop = ScoringWorker.stop

    def stop(self: ScoringWorker, timeout_s: float = 5.0) -> None:
        schedules.events.append("worker stop")
        real_stop(self, timeout_s)

    monkeypatch.setattr(ScoringWorker, "stop", stop)


@pytest.fixture
def credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_IMAP_USER", USER)
    monkeypatch.setenv("PROPULSE_IMAP_PASSWORD", PASSWORD)


def _serving(body: Body) -> None:
    assert entry.main(Serve(body), probe=Probe()) == entry.EXIT_OK


def _watch(app: FastAPI, *argv: str) -> int:
    return entry.main(argv=["watch", *argv], watch_client=lambda: WatchClient(TestClient(app)))


def _cli_lines(capsys: pytest.CaptureFixture[str]) -> tuple[list[str], list[dict[str, Any]]]:
    lines = capsys.readouterr().out.splitlines()
    audit = [json.loads(line) for line in lines if line.startswith("{")]
    return [line for line in lines if not line.startswith("{")], audit


def test_watch_run_turns_the_mailbox_into_offers_then_finds_nothing_new(
    data_dir: Path,
    credentials: None,
    server: FakeImapServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _watch(app, "run") == 0
        out, audit = _cli_lines(capsys)
        assert out == [
            "watcher run ok (manual): 2 messages, 16 cards, 16 created, 0 duplicates, "
            "0 unparsed, 0 ignored"
        ]
        [run] = [line for line in audit if line["event"] == "watcher.run"]
        assert run["component"] == "watcher"

        assert _watch(app, "run") == 0
        out, _ = _cli_lines(capsys)
        assert out == [
            "watcher run ok (manual): 2 messages, 16 cards, 0 created, 16 duplicates, "
            "0 unparsed, 0 ignored"
        ]

        offers, _ = OfferClient(TestClient(app)).queue(include_all=True)
        assert len(offers) == 16
        assert {offer.hydration for offer in offers} == {"snippet_only"}
        assert all(
            offer.listing_url.startswith("https://www.linkedin.com/jobs/view/") for offer in offers
        )

        assert _watch(app, "status") == 0
        out, _ = _cli_lines(capsys)
        assert out[0] == "source: ok"

    _serving(body)
    assert server.violations == []
    assert set(server.commands) <= ALLOWED
    assert all(message.flags == set() for message in server.messages)


def test_no_token_reaches_the_store_the_logs_or_the_audit(
    data_dir: Path, credentials: None, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        assert _watch(app, "run") == 0

    _serving(body)
    captured = capsys.readouterr()
    engine = build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    try:
        with StoreSessions(engine).unit_of_work() as uow:
            urls = list(uow.session.scalars(select(OfferRow.listing_url)))
            audit = [
                row.payload + (row.detail or "") for row in uow.session.scalars(select(AuditLogRow))
            ]
    finally:
        engine.dispose()
    assert len(urls) == 16
    stored = "\n".join(urls + audit) + captured.out + captured.err
    for marker in TOKEN_MARKERS:
        assert marker not in stored
    assert all("?" not in url for url in urls)


def test_without_credentials_the_run_is_unconfigured_and_connects_nowhere(
    data_dir: Path, server: FakeImapServer, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _watch(app, "run") == 0
        out, _ = _cli_lines(capsys)
        assert out[0].startswith("watcher run unconfigured (manual)")
        assert "companion key set imap" in out[1]

    _serving(body)
    assert server.connections == 0


def test_a_refused_login_is_degraded_auth_and_never_logs_the_password(
    data_dir: Path,
    credentials: None,
    server: FakeImapServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.password = "anotherpassword0"

    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _watch(app, "run") == 1
        out, _ = _cli_lines(capsys)
        assert out[0].startswith("watcher run degraded_auth (manual)")
        assert "companion key set imap" in out[1]
        assert _watch(app, "status") == 0
        out, _ = _cli_lines(capsys)
        assert out[0] == "source: degraded"
        assert out[2] == "last successful pull: never"
        assert OfferClient(TestClient(app)).queue(include_all=True)[0] == []

    _serving(body)
    captured = capsys.readouterr()
    assert PASSWORD not in captured.out + captured.err


def test_boot_starts_the_schedule_from_watcher_toml_and_stops_it(
    data_dir: Path, schedules: Schedules
) -> None:
    def body(app: FastAPI) -> None:
        assert schedules.events == ["start"]

    _serving(body)
    assert schedules.events == ["start", "stop", "worker stop"]  # the Watcher stops first
    [built] = schedules.built
    assert built["times"] == ("06:00", "18:00")
    assert built["timezone"] == "Europe/Paris"
    assert built["ready"]() is True  # the gate is green


def test_a_scheduled_job_records_a_schedule_run(
    data_dir: Path, credentials: None, schedules: Schedules, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        schedules.built[0]["job"]()
        capsys.readouterr()
        assert _watch(app, "status") == 0
        out, _ = _cli_lines(capsys)
        assert " schedule ok: 2 messages, 16 cards, 16 created" in out[1]

    _serving(body)


def test_an_invalid_watcher_toml_exits_5_before_any_store(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path_factory.mktemp("watcher") / "watcher.toml"
    bad.write_text("port = 143\n", encoding="utf-8")
    served: list[FastAPI] = []

    code = entry._serve(  # noqa: SLF001 - the one seam that takes the settings path
        entry.load_settings(),  # type: ignore[arg-type]
        served.append,
        Probe(),
        watcher_path=bad,
    )

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert served == []
    assert not (data_dir / DB_FILE_NAME).exists()
    assert capsys.readouterr().err.startswith("watcher.toml: ")


def test_main_stays_under_800_lines() -> None:
    source = Path(entry.__file__).read_text(encoding="utf-8")

    assert len(source.splitlines()) < 800


def test_a_job_added_by_hand_first_is_deduplicated_by_fingerprint(
    data_dir: Path, credentials: None, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        offers = OfferClient(TestClient(app))
        manual, created = offers.add(
            url="https://careers.example.test/nordlys/architecte",
            title="Architecte plateforme donnees H/F",
            company="NORDLYS CONSEIL",
            location="Ville de Paris",
            text="The full text, pasted by hand.",
        )
        assert created
        capsys.readouterr()

        assert _watch(app, "run") == 0
        out, _ = _cli_lines(capsys)
        assert out == [
            "watcher run ok (manual): 2 messages, 16 cards, 15 created, 1 duplicates, "
            "0 unparsed, 0 ignored"
        ]
        stored = offers.get(manual.display_no)
        assert (stored.source, stored.hydration) == ("manual", "pasted")

    _serving(body)


def test_a_schedule_that_cannot_start_still_stops_the_worker(
    data_dir: Path, schedules: Schedules, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no scheduler thread")

    monkeypatch.setattr(composition, "WatcherScheduler", refuse)

    with pytest.raises(RuntimeError, match="no scheduler thread"):
        entry.main(Serve(lambda app: None), probe=Probe())
    assert schedules.events == ["worker stop"]
