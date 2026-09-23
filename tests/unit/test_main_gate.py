"""The container refuses to start without a well-formed key, and never makes one up."""

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from propulse import main as entry
from propulse.config.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
VALID_KEY = "0123456789abcdef" * 4
REMEDY_LINE = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`\n"
)
SUBPROCESS_TIMEOUT_SECONDS = 60
MALFORMED = ["", "abc", "g" * 64, VALID_KEY + "0", VALID_KEY[:-1], f" {VALID_KEY[1:]}"]


class NeverWait:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


def test_missing_key_exits_non_zero_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    wait = NeverWait()

    assert entry.main(wait) != 0

    captured = capsys.readouterr()
    assert captured.err == REMEDY_LINE
    assert captured.out == ""
    assert wait.calls == 0


@pytest.mark.parametrize("value", MALFORMED)
def test_malformed_key_exits_non_zero_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", value)
    wait = NeverWait()

    assert entry.main(wait) != 0

    captured = capsys.readouterr()
    assert captured.err == REMEDY_LINE
    assert wait.calls == 0


def test_valid_key_waits_then_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    wait = NeverWait()

    assert entry.main(wait) == 0

    assert wait.calls == 1
    assert capsys.readouterr().err == ""


def test_settings_hold_the_key_as_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY.upper())

    settings = Settings()

    assert settings.db_key.get_secret_value() == VALID_KEY.upper()
    assert VALID_KEY.upper() not in repr(settings)
    assert VALID_KEY.upper() not in str(settings)


def test_settings_reject_a_malformed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", "short")

    with pytest.raises(ValidationError):
        Settings()


def test_settings_ignore_a_dotenv_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"PROPULSE_DB_KEY={VALID_KEY}\n", encoding="utf-8")

    assert entry.load_settings() is None


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_wait_ends_on_a_shutdown_signal_and_restores_handlers(signum: int) -> None:
    before = {sig: signal.getsignal(sig) for sig in entry.SHUTDOWN_SIGNALS}
    stop = threading.Event()

    def deliver() -> None:
        handler = signal.getsignal(signum)
        assert callable(handler)
        handler(signum, None)

    timer = threading.Timer(0.2, deliver)
    timer.start()
    entry.wait_for_shutdown(stop)
    timer.join()

    assert stop.is_set()
    assert {sig: signal.getsignal(sig) for sig in entry.SHUTDOWN_SIGNALS} == before


@pytest.mark.parametrize("value", [None, "not-a-key"], ids=["unset", "malformed"])
def test_bare_compose_process_exits_with_the_remedy(value: str | None, tmp_path: Path) -> None:
    env = {name: item for name, item in os.environ.items() if name != "PROPULSE_DB_KEY"}
    if value is not None:
        env["PROPULSE_DB_KEY"] = value
    env["PYTHONPATH"] = str(REPO_ROOT)

    completed = subprocess.run(
        [sys.executable, "-m", "propulse.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode != 0
    assert completed.stderr.strip() == REMEDY_LINE.strip()
    assert completed.stdout == ""
    assert list(tmp_path.iterdir()) == []
