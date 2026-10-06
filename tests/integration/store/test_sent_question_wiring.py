"""Story 9.6 wiring: ``Tu l'as envoyée ?`` over the composed services and the real store.

The question appears on the Brief once the handed-over window is reported closed, comes back
once on the next opening, is dismissed by ``Pas encore``, carries the version that fill typed,
and nothing (a closing, a re-read, a record or the companion going away) marks the Application.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse import composition
from propulse.adapters.driver import CompanionStatusClient
from propulse.adapters.store import StoreApplications, StorePrefills, StoreSessions
from propulse.domain.applications import ApplicationStatus
from propulse.domain.driver import (
    PROTOCOL_VERSION,
    CompanionStatus,
    DriverStatus,
    HandedOverWindow,
    WindowState,
)
from propulse.domain.offers import Offer
from propulse.domain.prefill import PrefillOutcome
from propulse.pipeline.sent_question import SentQuestions
from tests.integration.store.test_observed_forms_wiring import (
    GREEN,
    _composed,
    _test_host,  # noqa: F401 - the autouse fixture that lets TestClient's host through
)

APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
REF = "5d1c0f6a9b"  # pragma: allowlist secret


class FakeStatus:
    """The companion's ``status``, as the container reads it; counts each read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - the client's own
        self.answer: CompanionStatus | None = None
        self.reads = 0

    def report(self) -> CompanionStatus | None:
        self.reads += 1
        return self.answer


def _window(state: WindowState) -> CompanionStatus:
    window = HandedOverWindow(fill_ref=REF, state=state)
    return CompanionStatus(protocol=PROTOCOL_VERSION, handed_over=(window,))


def _filled(sessions: StoreSessions, offer: Offer, status: DriverStatus, version: int = 2) -> None:
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    outcome = PrefillOutcome(
        application_id=application.id,
        package_version=version,
        status=status,
        handed_over=status is DriverStatus.OK,
        at="2026-10-06T09:00:00.000Z",
        fill_ref=REF,
    )
    StorePrefills(sessions).add(outcome, offer_id=offer.id)


def _wired(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, StoreSessions, Offer, FakeStatus]:
    status = FakeStatus()
    monkeypatch.setattr(composition, "CompanionStatusClient", lambda *a, **k: status)
    services, sessions, offer = _composed(make_engine, tmp_path)
    return services, sessions, offer, status


def _status_of(sessions: StoreSessions, offer: Offer) -> ApplicationStatus:
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    return application.status


def test_the_question_is_wired_over_the_store_and_the_companion_status(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    """The ``wire_services`` test: one service, read by the Brief and served by its routes."""
    services, _, _ = _composed(make_engine, tmp_path)

    questions = services.sent_questions
    assert isinstance(questions, SentQuestions)
    assert services.brief._sent_question.__self__ is questions
    assert isinstance(questions._prefills, StorePrefills)
    assert questions._records is questions._prefills
    assert isinstance(questions._status, CompanionStatusClient)
    assert questions._application.__self__ is services.prefill_states._application.__self__  # type: ignore[union-attr]


def test_open_then_closed_then_once_more_then_never(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, sessions, offer, status = _wired(make_engine, tmp_path, monkeypatch)
    _filled(sessions, offer, DriverStatus.OK)
    before = _status_of(sessions, offer)
    no = offer.display_no
    status.answer = _window(WindowState.OPEN)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        waiting = client.get(f"/api/offers/{no}/brief").json()["data"]["sent_question"]
        reread = client.get(f"/api/offers/{no}/form/prefill/sent").json()["data"]
        status.answer = _window(WindowState.CLOSED)
        asked = client.get(f"/api/offers/{no}/form/prefill/sent").json()["data"]["question"]
        shown = client.post(
            f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": REF, "event": "shown"}
        ).json()["data"]
        reads = status.reads
        again = client.get(f"/api/offers/{no}/brief").json()["data"]["sent_question"]
        client.post(f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": REF, "event": "shown"})
        third = client.post(
            f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": REF, "event": "shown"}
        ).json()["data"]
        never = client.get(f"/api/offers/{no}/brief").json()["data"]["sent_question"]

    assert waiting == {
        "fill_ref": REF,
        "package_version": 2,
        "page_acted": False,
        "site_checked": False,
        "window": "open",
        "again": False,
        "presumed": False,
        "stale": False,
    }
    assert reread["question"]["window"] == "open" and reread["recorded"] is False
    assert asked["window"] == "closed" and asked["again"] is False
    assert shown["recorded"] is True and shown["question"]["again"] is True
    assert again["window"] == "closed" and again["again"] is True
    assert status.reads == reads  # once shown, the window is known closed: no more status read
    assert third["recorded"] is False  # a third showing is not recorded
    assert never is None
    assert _status_of(sessions, offer) == before  # nothing marked


def test_pas_encore_dismisses_the_question_for_that_fill_and_marks_nothing(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, sessions, offer, status = _wired(make_engine, tmp_path, monkeypatch)
    _filled(sessions, offer, DriverStatus.OK)
    before = _status_of(sessions, offer)
    no = offer.display_no
    status.answer = _window(WindowState.CLOSED)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        dismissed = client.post(
            f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": REF, "event": "not_yet"}
        ).json()["data"]
        brief = client.get(f"/api/offers/{no}/brief").json()["data"]
        other = client.post(
            f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": "other", "event": "not_yet"}
        ).json()["data"]

    assert dismissed == {"question": None, "recorded": True}
    assert brief["sent_question"] is None
    assert brief["latest_prefill"]["fill_ref"] == REF  # the records are no pre-fill
    assert other["recorded"] is False
    assert _status_of(sessions, offer) == before


def test_a_page_acted_fill_asks_with_its_own_wording_and_keeps_the_site_check(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, sessions, offer, status = _wired(make_engine, tmp_path, monkeypatch)
    _filled(sessions, offer, DriverStatus.PAGE_ACTED, version=3)
    no = offer.display_no
    # A running companion that no longer lists the fill restarted since: its stop closed it.
    status.answer = CompanionStatus(protocol=PROTOCOL_VERSION)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        client.post(f"/api/offers/{no}/form/prefill/sent", json={"fill_ref": REF, "event": "shown"})
        brief = client.get(f"/api/offers/{no}/brief").json()["data"]

    question = brief["sent_question"]
    assert question["page_acted"] is True and question["package_version"] == 3
    assert question["window"] == "closed"
    # A question record is no acknowledgement: the 6.6 check is still pending.
    assert brief["prefill_readiness"] == "check_employer_site"


def test_the_record_route_is_guarded_and_validates_its_body(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, sessions, offer, _ = _wired(make_engine, tmp_path, monkeypatch)
    _filled(sessions, offer, DriverStatus.OK)
    path = f"/api/offers/{offer.display_no}/form/prefill/sent"

    with TestClient(services.app(lambda: GREEN)) as client:
        unguarded_read = client.get(path)
        cross_read = client.get(
            path, headers={"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"}
        )
        unguarded = client.post(path, json={"fill_ref": REF, "event": "shown"})
        cross = client.post(
            path,
            json={"fill_ref": REF, "event": "shown"},
            headers={"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
        )
        marking = client.post(path, json={"fill_ref": REF, "event": "yes"}, headers=APP)
        extra = client.post(
            path, json={"fill_ref": REF, "event": "shown", "status": "submitted"}, headers=APP
        )

    assert unguarded.status_code == cross.status_code == 403
    assert unguarded_read.status_code == cross_read.status_code == 403
    assert marking.status_code == extra.status_code == 422
