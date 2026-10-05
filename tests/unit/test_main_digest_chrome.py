"""Quick fix QF-1 at boot: stored digest chrome is swept once, with one audit entry."""

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from propulse import main as entry
from propulse.adapters.store import (
    AuditLogRow,
    StoreOffers,
    StoreSessions,
    build_engine,
    run_migrations,
)
from propulse.config.settings import DB_FILE_NAME
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.pipeline.digest_chrome import CHROME_HIDDEN_EVENT, CHROME_HIDE_FAILED_EVENT
from tests.fixtures.boot import VALID_KEY

BROADEN = "Élargissez votre recherche"
RECOMMENDED = "Recommandations basées sur votre activité"


def _never_serve(app: object) -> None:
    return None


def _raw(native_id: str, title: str, company: str) -> RawOffer:
    return RawOffer(
        source=LINKEDIN_SOURCE,
        native_id=native_id,
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}/",
        snippet=f"{title} · {company} · Paris",
    )


def _engine(data_dir: Path) -> Engine:
    return build_engine(data_dir / DB_FILE_NAME, VALID_KEY)


def _add(data_dir: Path, *raws: RawOffer) -> list[Offer]:
    engine = _engine(data_dir)
    try:
        offers = StoreOffers(StoreSessions(engine))
        return [offers.add(raw, hydration="snippet_only", description=None).offer for raw in raws]
    finally:
        engine.dispose()


def _listed(data_dir: Path) -> list[Offer]:
    engine = _engine(data_dir)
    try:
        return StoreOffers(StoreSessions(engine)).list()
    finally:
        engine.dispose()


def _audit_events(data_dir: Path) -> list[AuditLogRow]:
    engine = _engine(data_dir)
    try:
        with Session(engine) as session:
            return list(session.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))
    finally:
        engine.dispose()


def _stdout_events(captured: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in captured.splitlines() if line.startswith("{")]


@pytest.fixture
def booted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A migrated data directory that has not booted yet: the sweep has not run."""
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    engine = _engine(tmp_path)
    try:
        run_migrations(engine)
    finally:
        engine.dispose()
    return tmp_path


def test_boot_hides_stored_chrome_and_names_it_in_one_entry(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real, chrome, partial = _add(
        booted,
        _raw("101", "Architecte A", "Societe A"),
        _raw("102", BROADEN, RECOMMENDED),
        _raw("103", "Architecte B", f"{RECOMMENDED}."),
    )

    assert entry.main(_never_serve) == entry.EXIT_OK

    [hidden] = [
        event
        for event in _stdout_events(capsys.readouterr().out)
        if event["event"] == CHROME_HIDDEN_EVENT
    ]
    assert hidden["event"] == "store.digest_chrome_hidden"
    assert (hidden["component"], hidden["level"]) == ("store", "warning")
    assert hidden["payload"] == {
        "count": 1,
        "offer_ids": [str(chrome.id)],
        "display_nos": [chrome.display_no],
        "suspect_ids": [str(partial.id)],
        "suspect_display_nos": [partial.display_no],
    }
    assert BROADEN not in json.dumps(hidden)
    assert [offer.id for offer in _listed(booted)] == [partial.id, real.id]
    rows = [row for row in _audit_events(booted) if row.event == CHROME_HIDDEN_EVENT]
    assert [row.id for row in rows] == [hidden["id"]]


def test_a_second_boot_writes_no_second_entry(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _add(booted, _raw("102", BROADEN, RECOMMENDED))
    assert entry.main(_never_serve) == entry.EXIT_OK
    capsys.readouterr()
    [later] = _add(booted, _raw("104", "Jobs for you", "Recommended for you"))

    assert entry.main(_never_serve) == entry.EXIT_OK

    events = [event["event"] for event in _stdout_events(capsys.readouterr().out)]
    assert CHROME_HIDDEN_EVENT not in events
    rows = [row for row in _audit_events(booted) if row.event == CHROME_HIDDEN_EVENT]
    assert len(rows) == 1
    assert [offer.id for offer in _listed(booted)] == [later.id]  # the sweep never runs again


def test_a_boot_without_chrome_records_nothing(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _add(booted, _raw("101", "Architecte A", "Societe A"))

    assert entry.main(_never_serve) == entry.EXIT_OK

    events = [event["event"] for event in _stdout_events(capsys.readouterr().out)]
    assert CHROME_HIDDEN_EVENT not in events
    assert CHROME_HIDE_FAILED_EVENT not in events


def test_a_failed_hiding_is_recorded_by_type_and_still_serves(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _add(booted, _raw("102", BROADEN, RECOMMENDED))

    def broken(sessions: object) -> None:
        raise RuntimeError(BROADEN)

    waited: list[bool] = []
    with monkeypatch.context() as patched:
        patched.setattr(entry, "sweep_digest_chrome", broken)
        assert entry.main(lambda app: waited.append(True)) == entry.EXIT_OK

    captured = capsys.readouterr()
    assert waited == [True]
    [failed] = [
        event
        for event in _stdout_events(captured.out)
        if event["event"] == CHROME_HIDE_FAILED_EVENT
    ]
    assert (failed["component"], failed["level"]) == ("store", "error")
    assert failed["payload"] == {"error_type": "RuntimeError"}
    assert BROADEN not in captured.out + captured.err
    assert len(_listed(booted)) == 1  # nothing hidden; the next boot retries

    assert entry.main(_never_serve) == entry.EXIT_OK

    assert _listed(booted) == []
