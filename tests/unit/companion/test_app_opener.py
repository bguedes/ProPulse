"""``start`` opens the app in the browser once ProPulse answers, once, unless told not to (9.1)."""

import io
import threading
import urllib.error
import urllib.request
import webbrowser
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from companion import __main__ as cli
from companion import app_opener, launcher
from companion.app_opener import (
    OTHER_SERVER,
    Answer,
    AppOpening,
    browser_skipped,
    default_opener,
    open_app,
)
from tests.unit.companion.support import NeverOpened

BASE_ENV = {"PATH": "/usr/bin"}
READY_URL = f"{launcher.APP_URL}{app_opener.READY_PATH}"
GATE_ENVELOPE = b'{"ok": true, "data": {}, "error": null, "meta": {}}'


class AnswersFrom:
    """A probe answering ``down`` until its ``n``-th ask (the first ask is the pre-check)."""

    def __init__(self, n: int = 2, answer: Answer = "propulse") -> None:
        self.n = n
        self.answer = answer
        self.asked: list[str] = []

    def __call__(self, url: str) -> Answer:
        self.asked.append(url)
        return self.answer if len(self.asked) >= self.n else "down"


class Opener:
    def __init__(self, result: object = True) -> None:
        self.result = result
        self.urls: list[str] = []
        self.done = threading.Event()

    def __call__(self, url: str) -> bool:
        self.urls.append(url)
        self.done.set()
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result  # type: ignore[return-value]


class WaitingRunner:
    """Stands in for Compose: runs until the browser was opened (or a short wait), then exits."""

    def __init__(self, opener: Opener, wait: float = 5.0) -> None:
        self.opener = opener
        self.wait = wait

    def __call__(self, argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
        self.opener.done.wait(self.wait)
        return 0


def _start(tmp_path: Path, probe: Any, opener: Opener, **kwargs: Any) -> int:  # noqa: ANN401
    wait = kwargs.pop("wait", 5.0)
    env = kwargs.pop("env", BASE_ENV)
    return launcher.start(
        runner=WaitingRunner(opener, wait=wait),
        base_env=env,
        env_file=tmp_path / ".env",
        probe=probe,
        opener=opener,
        **kwargs,
    )


# ------------------------------------------------------------------------------- the wait


def test_the_app_is_opened_once_after_it_answers(capsys: pytest.CaptureFixture[str]) -> None:
    probe = AnswersFrom(n=4)
    opener = Opener()
    opening = AppOpening(launcher.APP_URL, probe=probe, opener=opener, poll_seconds=0.001)

    assert opening.start()
    opener.done.wait(5)
    opening.stop()

    assert probe.asked == [READY_URL] * 4  # never opened before ProPulse answered
    assert opener.urls == [launcher.APP_URL]
    assert opening.opened == 1
    assert f"opened {launcher.APP_URL}" in capsys.readouterr().err


def test_another_server_answering_keeps_it_waiting() -> None:
    answers = iter(["down", "other", "other", "propulse"])
    asked: list[str] = []

    def probe(url: str) -> Answer:
        asked.append(url)
        return next(answers)  # type: ignore[return-value]

    opener = Opener()
    opening = AppOpening(launcher.APP_URL, probe=probe, opener=opener, poll_seconds=0.001)

    opening.start()
    opener.done.wait(5)
    opening.stop()

    assert len(asked) == 4
    assert opener.urls == [launcher.APP_URL]


@pytest.mark.parametrize("answer", ["other", "propulse"])
def test_a_server_already_on_the_address_is_named_and_nothing_opens(
    answer: Answer, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = Opener()
    opening = AppOpening(launcher.APP_URL, probe=lambda url: answer, opener=opener)

    assert opening.start() is False
    opening.stop()

    assert opener.urls == []
    assert OTHER_SERVER in capsys.readouterr().err


def test_nothing_is_opened_while_the_app_never_answers() -> None:
    never = NeverOpened()
    opening = AppOpening(
        launcher.APP_URL,
        probe=never.probe,  # type: ignore[arg-type]
        opener=never.open,
        poll_seconds=0.001,
    )

    opening.start()
    opening.stop()

    assert never.opened == []
    assert set(never.probes) == {READY_URL}


def test_a_wait_that_runs_out_prints_the_url_and_opens_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ticks = iter([0.0, 10.0, 20.0])
    never = NeverOpened()
    opening = AppOpening(
        launcher.APP_URL,
        probe=never.probe,  # type: ignore[arg-type]
        opener=never.open,
        poll_seconds=0.001,
        wait_seconds=5.0,
        clock=lambda: next(ticks),
    )

    opening.start()
    opening.stop()

    assert never.opened == []
    assert launcher.APP_URL in capsys.readouterr().err


def test_a_stop_between_the_answer_and_the_open_opens_nothing() -> None:
    """Deterministic: the probe answers, then the stop lands before the open may run."""
    answered = threading.Event()
    stopping = threading.Event()
    opener = Opener()
    calls = 0

    def probe(url: str) -> Answer:
        nonlocal calls
        calls += 1
        if calls == 1:
            return "down"  # the pre-check
        answered.set()
        assert stopping.wait(5)
        return "propulse"

    opening = AppOpening(launcher.APP_URL, probe=probe, opener=opener, poll_seconds=0.001)
    opening.start()
    assert answered.wait(5)

    stopper = threading.Thread(target=opening.stop)
    stopper.start()
    assert opening._wake.wait(5)  # set under the lock, with the stop flag, by stop()
    stopping.set()  # only now may the probe answer, and the open be tried
    stopper.join(5)

    assert opener.urls == []
    assert opening.opened == 0
    assert opening._thread is not None and not opening._thread.is_alive()


@pytest.mark.parametrize("failure", [RuntimeError("boom"), OSError("no display")])
def test_a_probe_that_raises_prints_the_url(
    failure: BaseException, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = 0

    def probe(url: str) -> Answer:
        nonlocal calls
        calls += 1
        if calls == 1:
            return "down"
        raise failure

    opener = Opener()
    opening = AppOpening(launcher.APP_URL, probe=probe, opener=opener, poll_seconds=0.001)
    opening.start()
    opening.stop()

    assert opener.urls == []
    assert f"open {launcher.APP_URL}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "failure", [False, None, webbrowser.Error("no runnable browser"), RuntimeError("boom")]
)
def test_a_browser_that_cannot_open_prints_the_url_and_never_claims_it(
    failure: object, capsys: pytest.CaptureFixture[str]
) -> None:
    assert open_app(launcher.APP_URL, Opener(failure)) is False

    err = capsys.readouterr().err
    assert f"open {launcher.APP_URL}" in err
    assert "opened" not in err
    assert "Remedy" not in err


# -------------------------------------------------------------------- the default opener


class FakeBrowser:
    def __init__(self, name: str) -> None:
        self.name = name
        self.opened: list[tuple[str, int]] = []

    def open(self, url: str, new: int = 0) -> bool:
        self.opened.append((url, new))
        return True


@pytest.mark.parametrize("name", ["lynx", "w3m", "links", "www-browser", "/usr/bin/elinks"])
def test_a_console_browser_is_never_used(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    browser = FakeBrowser(name)
    monkeypatch.setattr(app_opener.webbrowser, "get", lambda: browser)

    assert default_opener(launcher.APP_URL) is False
    assert browser.opened == []


def test_a_graphical_browser_gets_a_new_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = FakeBrowser("firefox")
    monkeypatch.setattr(app_opener.webbrowser, "get", lambda: browser)

    assert default_opener(launcher.APP_URL) is True
    assert browser.opened == [(launcher.APP_URL, 2)]


def test_no_browser_at_all_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def none() -> None:
        raise webbrowser.Error("could not locate runnable browser")

    monkeypatch.setattr(app_opener.webbrowser, "get", none)

    assert default_opener(launcher.APP_URL) is False


# ------------------------------------------------------------------------------ the probe


class Reply(io.BytesIO):
    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _patched(monkeypatch: pytest.MonkeyPatch, outcome: object) -> list[tuple[str, float]]:
    calls: list[tuple[str, float]] = []

    def opened(url: str, timeout: float) -> Reply:
        calls.append((url, timeout))
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, bytes)
        return Reply(outcome)

    monkeypatch.setattr(app_opener._LOOPBACK, "open", opened)
    return calls


def _proxies(opener: urllib.request.OpenerDirector) -> list[dict[str, str]]:
    return [
        handler.proxies
        for handler in opener.handlers
        if isinstance(handler, urllib.request.ProxyHandler) and handler.proxies
    ]


def test_the_probe_never_goes_through_a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("http_proxy", "http://proxy.invalid:3128")
    assert _proxies(urllib.request.build_opener())  # a default opener would use it

    assert _proxies(app_opener.loopback_opener()) == []
    assert _proxies(app_opener._LOOPBACK) == []


def test_propulse_answers_with_its_gate_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _patched(monkeypatch, GATE_ENVELOPE)

    assert app_opener.app_answers(READY_URL) == "propulse"
    assert calls == [(READY_URL, app_opener.PROBE_TIMEOUT_SECONDS)]


@pytest.mark.parametrize(
    "body", [b"<html>It works!</html>", b'{"status": "ready"}', b"[1, 2]", b"\xff\xfe"]
)
def test_any_other_reply_is_another_server(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    _patched(monkeypatch, body)

    assert app_opener.app_answers(READY_URL) == "other"


def test_an_error_status_counts_by_its_body(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = urllib.error.HTTPError(
        READY_URL, 503, "Unavailable", Message(), io.BytesIO(b'{"ok": false}')
    )
    _patched(monkeypatch, envelope)
    assert app_opener.app_answers(READY_URL) == "propulse"

    other = urllib.error.HTTPError(READY_URL, 404, "Not Found", Message(), io.BytesIO(b"nope"))
    _patched(monkeypatch, other)
    assert app_opener.app_answers(READY_URL) == "other"


@pytest.mark.parametrize(
    "error", [urllib.error.URLError("refused"), ConnectionResetError(), TimeoutError()]
)
def test_the_probe_says_down_when_nothing_answers(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    _patched(monkeypatch, error)

    assert app_opener.app_answers(READY_URL) == "down"


# --------------------------------------------------------------------------- with start


def test_start_opens_the_app_once_it_answers(tmp_path: Path) -> None:
    probe = AnswersFrom()
    opener = Opener()

    assert _start(tmp_path, probe, opener) == 0

    assert opener.urls == [launcher.APP_URL]
    assert probe.asked == [READY_URL, READY_URL]


def test_start_names_a_server_already_there_and_opens_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = Opener()

    assert _start(tmp_path, lambda url: "other", opener, wait=0.05) == 0

    assert opener.urls == []
    assert OTHER_SERVER in capsys.readouterr().err


def test_no_browser_skips_the_opening(tmp_path: Path) -> None:
    probe = AnswersFrom()
    opener = Opener()

    assert _start(tmp_path, probe, opener, wait=0.05, open_browser=False) == 0

    assert probe.asked == []
    assert opener.urls == []


@pytest.mark.parametrize("value", ["1", "true", " YES "])
def test_the_env_var_skips_the_opening(tmp_path: Path, value: str) -> None:
    probe = AnswersFrom()
    opener = Opener()

    env = {**BASE_ENV, app_opener.NO_BROWSER_VAR: value}
    assert _start(tmp_path, probe, opener, wait=0.05, env=env) == 0

    assert probe.asked == []
    assert opener.urls == []


def test_the_dotenv_setting_skips_the_opening_unless_the_shell_says_otherwise(
    tmp_path: Path,
) -> None:
    (tmp_path / ".env").write_text("PROPULSE_NO_BROWSER=1  # quiet starts\n", encoding="utf-8")
    probe = AnswersFrom()
    opener = Opener()

    assert _start(tmp_path, probe, opener, wait=0.05) == 0
    assert probe.asked == []

    shell = {**BASE_ENV, app_opener.NO_BROWSER_VAR: ""}  # the shell wins, as for Compose
    assert _start(tmp_path, probe, opener, env=shell) == 0
    assert opener.urls == [launcher.APP_URL]


@pytest.mark.parametrize(
    ("setting", "flag", "skipped"),
    [
        (None, False, False),
        ("0", False, False),
        ("", False, False),
        ("1", False, True),
        (None, True, True),
    ],
)
def test_browser_skipped(setting: str | None, flag: bool, skipped: bool) -> None:
    assert browser_skipped(setting, no_browser=flag) is skipped


@pytest.mark.parametrize(
    ("argv", "expected"), [(["start"], True), (["start", "--no-browser"], False)]
)
def test_cli_start_passes_the_flag(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: bool
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(launcher, "start", lambda **kwargs: calls.append(kwargs) or 0)

    assert cli.main(argv) == 0
    assert calls == [{"open_browser": expected}]
