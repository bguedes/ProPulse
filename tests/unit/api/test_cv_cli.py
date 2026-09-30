"""The ``cv import`` client flow: a declined, interrupted or unshown draft is always discarded."""

from uuid import UUID

import httpx
import pytest

from propulse import observability
from propulse.api import cv_cli
from propulse.api.cv_cli import DISCARD_FAILED_NOTE, NOT_SAVED, NOT_SAVED_DRAFT_KEPT
from propulse.api.cv_client import TIMED_OUT, CvApiError, CvClient
from propulse.domain.cv import summarize
from propulse.domain.inputs import ConfirmResult, DraftStarted
from tests.fixtures.cv.persona import faithful_document

DRAFT = UUID(int=7)


class FakeClient:
    """Answers the import with a draft; records every discard and confirm."""

    def __init__(self, *, discard_error: CvApiError | None = None) -> None:
        self.discarded: list[UUID] = []
        self.confirmed: list[UUID] = []
        self.discard_error = discard_error

    def start_import(self, read_timeout_s: float) -> DraftStarted:
        summary = summarize(faithful_document(), claim_count=15, voice_samples=0)
        return DraftStarted(draft_id=DRAFT, summary=summary)

    def discard(self, draft_id: UUID) -> None:
        self.discarded.append(draft_id)
        if self.discard_error is not None:
            raise self.discard_error

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        self.confirmed.append(draft_id)
        raise AssertionError("not expected in these tests")


def _run(client: FakeClient) -> int:
    return cv_cli._import(client, yes=False, read_timeout_s=60.0)  # type: ignore[arg-type]


def _answer(monkeypatch: pytest.MonkeyPatch, answer: bool | BaseException) -> None:
    def ask(question: str) -> bool:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(observability, "ask_yes_no", ask)


def test_a_declined_draft_whose_discard_fails_still_says_not_saved_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _answer(monkeypatch, answer=False)
    client = FakeClient(discard_error=CvApiError(TIMED_OUT, "ProPulse did not answer in time"))

    assert _run(client) == 0

    out = capsys.readouterr().out
    assert NOT_SAVED_DRAFT_KEPT in out
    assert f"{DISCARD_FAILED_NOTE}app_timeout: ProPulse did not answer in time" in out
    assert NOT_SAVED not in out
    assert client.discarded == [DRAFT]


def test_ctrl_c_at_the_question_discards_the_draft(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _answer(monkeypatch, answer=KeyboardInterrupt())
    client = FakeClient()

    assert _run(client) == 0

    assert NOT_SAVED in capsys.readouterr().out
    assert (client.discarded, client.confirmed) == ([DRAFT], [])


def test_a_summary_that_could_not_be_written_discards_the_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability, "write_cv_lines", lambda lines: False)
    client = FakeClient(discard_error=CvApiError(TIMED_OUT, "late"))

    assert _run(client) == 1

    assert (client.discarded, client.confirmed) == ([DRAFT], [])


def _timing_out() -> CvClient:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    return CvClient(httpx.Client(base_url="http://app", transport=httpx.MockTransport(handler)))


def test_each_call_names_its_own_timeout() -> None:
    client = _timing_out()
    calls = {
        "import": lambda: client.start_import(60.0),
        "discard": lambda: client.discard(DRAFT),
        "confirm": lambda: client.confirm(DRAFT),
        "claims": client.claims,
    }
    messages: dict[str, str] = {}
    for name, call in calls.items():
        with pytest.raises(CvApiError) as raised:
            call()
        assert raised.value.code == TIMED_OUT
        messages[name] = raised.value.message

    assert "the import is still running" in messages["import"]
    assert "not discarded" in messages["discard"]
    assert "`cv claims`" in messages["confirm"]
    assert "run the command again" in messages["claims"]
    assert len(set(messages.values())) == 4
