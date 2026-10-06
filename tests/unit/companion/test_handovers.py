"""Story 9.6: the companion's ``status`` reports the handed-over window, in memory only.

A fill whose plan carries an opaque ``fill_ref`` is listed by the existing ``status`` operation
once its window is handed over (open), and again once that window closes, by hand or at the
companion's stop (closed). The reply carries the protocol version and, per window, the reference
and the state only; the host and the closing time stay in memory. Nothing is written to disk, the
protocol keeps exactly its three operations, and the reference round-trips from ``fill_form`` to
``status`` through the container's two clients, which leave an unset reference out.
"""

import builtins
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fake_browser import FakeLauncher, FakePage, fixture_pages
from pydantic import SecretStr

from companion.driver import DriverStop, FormDriver
from companion.driver._handovers import Handovers
from companion.protocol import BodyInvalid, CompanionServer, operations
from propulse.adapters.driver import CompanionFormDriver, CompanionStatusClient
from propulse.domain.driver import (
    PROTOCOL_VERSION,
    CompanionStatus,
    DriverStatus,
    FillPlan,
    HandedOverWindow,
    WindowState,
)
from tests.fixtures.forms.server import admit_loopback, no_floor

BASE = "http://127.0.0.1:8765"
SINGLE = f"{BASE}/single_field.html"
TOKEN = "minted-token-for-handover-tests"


class Pages:
    def __init__(self) -> None:
        self.made: list[FakePage] = []

    def __call__(self) -> FakePage:
        page = FakePage(fixture_pages(BASE))
        self.made.append(page)
        return page


@contextmanager
def driving() -> Iterator[tuple[FormDriver, FakeLauncher, Pages, DriverStop]]:
    pages = Pages()
    launcher = FakeLauncher(pages)
    stop = DriverStop()
    driver = FormDriver(
        admit_loopback, launcher=launcher, stop=stop, floor=no_floor, poll_seconds=0.01
    )
    try:
        yield driver, launcher, pages, stop
    finally:
        stop.close(timeout=5)
        _join(driver)


def _join(driver: FormDriver) -> None:
    worker = driver._worker
    if worker is not None:
        worker.join(timeout=5)
        assert not worker.is_alive()


def _status(stop: DriverStop, driver: FormDriver) -> dict[str, Any]:
    return operations(driver, stop.handovers.report)["status"].handler({})


def test_status_reports_the_window_open_then_closed_by_hand() -> None:
    with driving() as (driver, launcher, pages, stop):
        result = driver.fill_form(FillPlan(url=SINGLE, fill_ref="fill-1"))
        assert result.status is DriverStatus.OK

        opened = _status(stop, driver)
        assert opened == {
            "status": "running",
            "protocol": 2,
            "handed_over": [{"fill_ref": "fill-1", "state": "open"}],
        }

        pages.made[-1].close_by_hand()
        assert launcher.browsers[-1].closed.wait(5)
        _join(driver)
        closed = _status(stop, driver)
        [kept] = stop.handovers.remembered()

    # Only the reference and the state travel; the host and the time stay in memory.
    assert closed["handed_over"] == [{"fill_ref": "fill-1", "state": "closed"}]
    assert kept.host == "127.0.0.1" and kept.closed_at is not None


def test_the_companion_stop_closes_the_window_and_status_says_closed() -> None:
    with driving() as (driver, launcher, _, stop):
        driver.fill_form(FillPlan(url=SINGLE, fill_ref="fill-2"))
        assert stop.handovers.report().window("fill-2") is not None
        stop.close(timeout=5)

        assert launcher.browsers[-1].closed.is_set()
        window = stop.handovers.report().window("fill-2")

    assert window is not None
    assert window.state is WindowState.CLOSED


def test_a_fill_without_a_reference_is_not_listed() -> None:
    with driving() as (driver, _, _, stop):
        driver.fill_form(FillPlan(url=SINGLE))

        assert stop.handovers.report() == CompanionStatus(protocol=PROTOCOL_VERSION)


def test_a_refused_fill_is_never_handed_over_nor_listed() -> None:
    with driving() as (driver, _, _, stop):
        result = driver.fill_form(
            FillPlan(url="https://www.linkedin.com/jobs/view/1", fill_ref="fill-3")
        )

        assert result.status is DriverStatus.JOB_BOARD_REFUSED
        assert stop.handovers.report().handed_over == ()


def test_the_memory_is_bounded_newest_last_and_a_reference_reused_is_listed_once() -> None:
    moments = iter(datetime(2026, 10, 6, 9, tzinfo=UTC) + timedelta(seconds=n) for n in range(9))
    handovers = Handovers(clock=lambda: next(moments), limit=3)
    for number in range(5):
        handovers.handed_over(f"fill-{number}", "boards.greenhouse.io")
    handovers.closed("fill-3")
    handovers.handed_over("fill-4", "boards.greenhouse.io")
    handovers.closed("unknown")
    handovers.closed(None)

    listed = handovers.report().handed_over

    assert [item.fill_ref for item in listed] == ["fill-2", "fill-3", "fill-4"]
    assert listed[1] == HandedOverWindow(fill_ref="fill-3", state=WindowState.CLOSED)
    assert listed[2].state is WindowState.OPEN
    assert handovers.remembered()[1].closed_at == datetime(2026, 10, 6, 9, tzinfo=UTC)


@pytest.mark.parametrize("limit", [0, -1, 17])
def test_the_memory_bound_is_one_to_the_maximum(limit: int) -> None:
    with pytest.raises(ValueError, match="limit"):
        Handovers(limit=limit)


def test_a_window_closed_twice_keeps_its_first_closing_time() -> None:
    moments = iter([datetime(2026, 10, 6, 9, tzinfo=UTC), datetime(2026, 10, 6, 10, tzinfo=UTC)])
    handovers = Handovers(clock=lambda: next(moments))
    handovers.handed_over("fill-1", "jobs.lever.co")
    handovers.closed("fill-1")
    handovers.closed("fill-1")

    [window] = handovers.remembered()

    assert window.closed_at == datetime(2026, 10, 6, 9, tzinfo=UTC)


def test_nothing_is_written_to_disk_while_handing_over_and_closing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    writes: list[str] = []
    real_open = builtins.open

    def watched_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        if any(flag in mode for flag in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    def refused(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        writes.append(repr(args))

    monkeypatch.setattr(builtins, "open", watched_open)
    monkeypatch.setattr(Path, "write_text", refused)
    monkeypatch.setattr(Path, "write_bytes", refused)
    monkeypatch.setattr(Path, "mkdir", refused)
    monkeypatch.setattr(os, "makedirs", refused)
    monkeypatch.chdir(tmp_path)

    with driving() as (driver, launcher, pages, stop):
        driver.fill_form(FillPlan(url=SINGLE, fill_ref="fill-4"))
        _status(stop, driver)
        pages.made[-1].close_by_hand()
        assert launcher.browsers[-1].closed.wait(5)
        _join(driver)
        _status(stop, driver)

    assert writes == []
    assert list(tmp_path.iterdir()) == []


def test_the_protocol_keeps_three_operations_and_refuses_a_malformed_reference() -> None:
    with driving() as (driver, _, _, stop):
        registry = operations(driver, stop.handovers.report)

        assert set(registry) == {"status", "read_form", "fill_form"}
        with pytest.raises(BodyInvalid):
            registry["fill_form"].handler({"url": SINGLE, "fill_ref": "../etc/passwd"})


def test_the_reference_round_trips_from_fill_form_to_status_through_the_clients() -> None:
    with driving() as (driver, launcher, pages, stop):
        server = CompanionServer(TOKEN, operations(driver, stop.handovers.report))
        server.start()
        try:
            url = f"http://127.0.0.1:{server.port}"
            filled = CompanionFormDriver(url, SecretStr(TOKEN)).fill_form(
                FillPlan(url=SINGLE, fill_ref="0f8e2a")
            )
            status = CompanionStatusClient(url, SecretStr(TOKEN))
            opened = status.report()
            pages.made[-1].close_by_hand()
            assert launcher.browsers[-1].closed.wait(5)
            _join(driver)
            closed = status.report()
            refused = CompanionStatusClient(url, SecretStr("another-token")).report()
        finally:
            server.stop()

    assert filled.status is DriverStatus.OK
    assert opened is not None and opened.window("0f8e2a") is not None
    assert opened.window("0f8e2a").state is WindowState.OPEN  # type: ignore[union-attr]
    assert closed is not None and closed.window("0f8e2a").state is WindowState.CLOSED  # type: ignore[union-attr]
    assert refused is None  # a wrong token reads nothing


def test_a_plan_without_a_reference_does_not_send_the_field() -> None:
    """An older companion refuses unknown fields: an unset reference is left out."""
    sent: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(500)

    client = CompanionFormDriver(
        "http://127.0.0.1:1", SecretStr(TOKEN), transport=httpx.MockTransport(handler)
    )
    client.fill_form(FillPlan(url=SINGLE))
    client.fill_form(FillPlan(url=SINGLE, fill_ref="ab12"))

    assert b"fill_ref" not in sent[0]
    assert b'"fill_ref":"ab12"' in sent[1].replace(b" ", b"")
