"""Story 2.10 end to end: the served app adds, shows and lists manual Offers; the ``offer`` CLI.

The app is booted by ``main`` on a real keyed store in ``tmp_path``. Each scenario runs inside
``serve``, while the audit sink is wired.
"""

import io
import json
import shutil
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse import main as entry
from propulse.api import app as app_module
from propulse.api.offer_cli import MAX_STDIN_BYTES
from propulse.api.offer_client import OfferClient
from propulse.pipeline.scoring_worker import ScoringWorker
from tests.fixtures.cv.fakes import DOCX_FIXTURE, FakeGateway

VALID_KEY = "0123456789abcdef" * 4
CLI_HEADERS = {"X-ProPulse-Client": "cli"}
URL = "https://jobs.example.com/view/42/?utm_source=linkedin#apply"
TEXT = "PROPULSE-OFFER-TEXT: we are hiring a Solution Architect in Paris, hybrid."
ADD = ["offer", "add", "--url", URL, "--title", "Solution Architect", "--company", "Example"]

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


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: FakeGateway())
    # The background Scorer (story 2.4, covered by test_main_scoring) would emit its own entries
    # while these scenarios read the audit lines; it is not started here.
    monkeypatch.setattr(ScoringWorker, "start", lambda self, ready=None: None)
    (tmp_path / "inbox").mkdir()
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")  # the gate goes green
    return tmp_path


def _serving(body: Body) -> None:
    assert entry.main(Serve(body), probe=Probe()) == entry.EXIT_OK


def _stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    _stdin(monkeypatch, text)
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _split(capsys: pytest.CaptureFixture[str]) -> tuple[list[str], list[dict[str, Any]], str]:
    """The CLI's own stdout lines, the audit lines, and stderr."""
    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    audit = [json.loads(line) for line in lines if line.startswith("{")]
    return [line for line in lines if not line.startswith("{")], audit, captured.err


def test_add_twice_reports_the_same_number(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, ADD, monkeypatch, TEXT.encode()) == 0
        out, audit, _ = _split(capsys)
        assert out == ["Offer #1 created"]
        [created] = [line for line in audit if line["event"] == "offer.created"]
        assert (created["actor"], created["component"]) == ("bruno", "api")

        assert _cli(app, ADD, monkeypatch, TEXT.encode()) == 0
        out, audit, _ = _split(capsys)
        assert out == ["already Offer #1"]
        assert [line["event"] for line in audit] == ["offer.deduplicated"]

    _serving(body)


def test_the_offer_text_never_reaches_stdout(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        assert _cli(app, ADD, monkeypatch, TEXT.encode()) == 0
        assert _cli(app, ["offer", "show", "1"], monkeypatch) == 0
        assert _cli(app, ["offer", "list"], monkeypatch) == 0

    _serving(body)
    captured = capsys.readouterr()
    assert "PROPULSE-OFFER-TEXT" not in captured.out + captured.err


def test_show_and_list_through_the_cli(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        assert _cli(app, [*ADD, "--location", "Paris"], monkeypatch, TEXT.encode()) == 0
        other = ["offer", "add", "--url", "https://example.org/2", "--title", "Data Architect"]
        assert _cli(app, [*other, "--company", "Other"], monkeypatch, b"Second offer.") == 0
        capsys.readouterr()

        assert _cli(app, ["offer", "show", "1"], monkeypatch) == 0
        out, _, _ = _split(capsys)
        assert out[0].startswith("Offer #1 ")
        assert "location: Paris" in out
        assert f"url: {URL}" in out
        assert "source: manual" in out
        assert "hydration: pasted" in out

        assert _cli(app, ["offer", "list"], monkeypatch) == 0
        out, _, _ = _split(capsys)
        assert out == [
            "#2 Data Architect | Other | -",
            "#1 Solution Architect | Example | Paris",
            "2 offers",
        ]

    _serving(body)


def test_an_unknown_offer_exits_1(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, ["offer", "show", "999"], monkeypatch) == 1
        assert capsys.readouterr().err.startswith("offer_not_found: ")

    _serving(body)


@pytest.mark.parametrize(
    ("argv", "text", "reason"),
    [
        (ADD, b"", "invalid_input: text: "),
        (ADD, b"  \n ", "invalid_input: text: "),
        (ADD, b"\xff\xfe\xfa", "invalid_input: text: stdin is not UTF-8"),
        (ADD, b"x" * (MAX_STDIN_BYTES + 1), "invalid_input: text: must be 1 to 100000"),
        (
            ["offer", "add", "--url", "ftp://x/y", "--title", "T", "--company", "C"],
            b"text",
            "invalid_input: url: ",
        ),
    ],
    ids=["empty", "blank", "not-utf8", "too-long", "bad-scheme"],
)
def test_bad_input_exits_2_with_the_reason(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    text: bytes,
    reason: str,
) -> None:
    def body(app: FastAPI) -> None:
        capsys.readouterr()
        assert _cli(app, argv, monkeypatch, text) == 2
        assert capsys.readouterr().err.startswith(reason)
        assert TestClient(app).get("/api/offers").json()["data"] == []

    _serving(body)


def test_a_maximum_length_text_with_a_bom_is_accepted(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = "\U0001f600" * 100_000  # 4 UTF-8 bytes each: the byte budget, plus the BOM

    def body(app: FastAPI) -> None:
        assert _cli(app, ADD, monkeypatch, ("\ufeff" + text).encode()) == 0
        offer = TestClient(app).get("/api/offers/1").json()["data"]
        assert offer["description"] == text

    _serving(body)


def test_a_utf8_bom_is_dropped(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        assert _cli(app, ADD, monkeypatch, "﻿Café offer.".encode()) == 0
        offer = TestClient(app).get("/api/offers/1").json()["data"]
        assert offer["description"] == "Café offer."

    _serving(body)


def test_concurrent_identical_posts_store_one_row(data_dir: Path) -> None:
    payload = {"url": URL, "title": "T", "company": "C", "text": TEXT}

    def body(app: FastAPI) -> None:
        client = TestClient(app, headers=CLI_HEADERS)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: client.post("/api/offers", json=payload), range(4)))
        assert sorted(response.status_code for response in responses) == [200, 200, 200, 201]
        numbers = {response.json()["data"]["offer"]["display_no"] for response in responses}
        assert numbers == {1}
        assert len(client.get("/api/offers").json()["data"]) == 1

    _serving(body)


@pytest.mark.parametrize(
    "argv",
    [
        ["offer"],
        ["offer", "add", "--url", URL, "--title", "T"],
        ["offer", "show"],
        ["offer", "show", "../gate"],
        ["offer", "show", "-1"],
    ],
)
def test_usage_errors_exit_2_before_any_request(argv: list[str]) -> None:
    def never() -> OfferClient:
        raise AssertionError("no request on a usage error")

    with pytest.raises(SystemExit) as raised:
        entry.main(argv=argv, offer_client=never)

    assert raised.value.code == 2


def test_an_unreachable_app_exits_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(refuse))

    assert entry.main(argv=["offer", "list"], offer_client=lambda: OfferClient(client)) == 1
    assert capsys.readouterr().err.startswith("app_unreachable: ")


def test_an_unreadable_stdin_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", None)

    def never() -> OfferClient:
        raise AssertionError("no request without a text")

    assert entry.main(argv=ADD, offer_client=never) == 2
    assert capsys.readouterr().err.startswith("invalid_input: text: stdin could not be read")
