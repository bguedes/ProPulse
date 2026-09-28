"""The background jobs wait only for the checks they need (epic-2 retro A4), wired at boot.

The scheduled Watcher needs the keychain alone. The Scorer needs the full gate when its own
``SCORER`` row runs on a local server, and only the keychain and the CV when it runs hosted.
The app refuses only its model routes while the gate is red (the manual Watcher run is let
through), and every reader shares one cache. The rules themselves are in
``test_background_readiness``.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse import composition
from propulse import main as entry
from propulse.api import app as app_module
from propulse.api.watcher import WATCHER_RUN_PATH
from propulse.pipeline.scoring_worker import ScoringWorker
from tests.fixtures.boot import Probe, drop_cv, inference_env
from tests.fixtures.hosted import KEY_VAR, SENTINEL, hosted_files

type Ready = Callable[[], bool]


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A keyed data directory, the CV expected in its inbox, and a test inference URL."""
    return inference_env(monkeypatch, tmp_path)


class Readiness:
    """Records the readiness each background job was started with, and reads it while served."""

    def __init__(self) -> None:
        self.scorer: Ready | None = None
        self.watcher: Ready | None = None
        self.seen: dict[str, bool] = {}

    def serve(self, app: FastAPI) -> None:
        assert self.scorer is not None
        self.seen["scorer"] = self.scorer()
        if self.watcher is not None:
            self.seen["watcher"] = self.watcher()


@pytest.fixture
def readiness(monkeypatch: pytest.MonkeyPatch) -> Readiness:
    recorded = Readiness()
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)
    _record_jobs(monkeypatch, recorded)
    return recorded


@pytest.fixture
def cached_readiness(monkeypatch: pytest.MonkeyPatch) -> Readiness:
    """The jobs' readiness with the app's real TTL."""
    recorded = Readiness()
    _record_jobs(monkeypatch, recorded)
    return recorded


def _record_jobs(monkeypatch: pytest.MonkeyPatch, recorded: Readiness) -> None:

    def start(self: ScoringWorker, ready: Ready) -> None:
        recorded.scorer = ready

    def start_watcher(self: composition.Services, ready: Ready) -> Callable[[], None]:
        recorded.watcher = ready
        return lambda: None

    monkeypatch.setattr(ScoringWorker, "start", start)
    monkeypatch.setattr(ScoringWorker, "stop", lambda self, timeout_s=5.0: None)
    monkeypatch.setattr(composition.Services, "start_watcher", start_watcher)


def _boot(readiness: Readiness, probe: Probe, **paths: Any) -> dict[str, bool]:  # noqa: ANN401
    assert entry.main(readiness.serve, probe=probe, **paths) == entry.EXIT_OK
    return readiness.seen


def _hosted_scorer(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    monkeypatch.setenv(KEY_VAR, SENTINEL)
    return hosted_files(tmp_path_factory.mktemp("config"), effort='effort = "none"\n')


def test_the_watcher_runs_while_the_local_server_is_down_and_the_cv_missing(
    data_dir: Path, readiness: Readiness
) -> None:
    manual: list[int] = []

    def serve(app: FastAPI) -> None:
        readiness.serve(app)
        manual.append(
            TestClient(app).post(WATCHER_RUN_PATH, headers={"X-ProPulse-Client": "cli"}).status_code
        )

    assert entry.main(serve, probe=Probe(answers=False)) == entry.EXIT_OK

    assert readiness.seen == {"scorer": False, "watcher": True}
    # A red gate refuses only the model routes: the manual run is let through (J2).
    assert manual == [200]


def test_a_local_scorer_waits_for_the_local_server(data_dir: Path, readiness: Readiness) -> None:
    drop_cv(data_dir)

    assert _boot(readiness, Probe(answers=False))["scorer"] is False


def test_a_local_scorer_runs_once_the_whole_gate_is_green(
    data_dir: Path, readiness: Readiness
) -> None:
    drop_cv(data_dir)

    assert _boot(readiness, Probe())["scorer"] is True


def test_a_hosted_scorer_runs_while_the_local_server_is_down(
    data_dir: Path,
    readiness: Readiness,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drop_cv(data_dir)
    paths = _hosted_scorer(tmp_path_factory, monkeypatch)

    seen = _boot(readiness, Probe(answers=False), **paths)

    assert seen == {"scorer": True, "watcher": True}


def test_a_hosted_scorer_still_waits_for_the_cv(
    data_dir: Path,
    readiness: Readiness,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _hosted_scorer(tmp_path_factory, monkeypatch)

    assert _boot(readiness, Probe(answers=False), **paths)["scorer"] is False


def test_the_app_and_both_jobs_share_one_probe_round(
    data_dir: Path, cached_readiness: Readiness
) -> None:
    drop_cv(data_dir)
    probe = Probe()
    rounds: list[int] = []

    def serve(app: FastAPI) -> None:
        before = len(probe.urls)
        cached_readiness.serve(app)
        TestClient(app).get("/api/gate")
        assert cached_readiness.scorer is not None
        assert cached_readiness.watcher is not None
        cached_readiness.scorer()
        cached_readiness.watcher()
        rounds.append(len(probe.urls) - before)

    assert entry.main(serve, probe=probe) == entry.EXIT_OK

    assert cached_readiness.seen == {"scorer": True, "watcher": True}
    assert rounds[0] <= 1  # one local server, probed at most once within the TTL
