"""Test doubles and environments for booting the app through ``propulse.main``.

``entry.main`` takes a ``serve`` callable (uvicorn in production) and a ``probe`` (the local
inference check). These stand-ins, and the environment helpers that point boot at a keyed data
directory in ``tmp_path``, are shared by the ``test_main_*`` modules.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse.adapters.llm.probe import ProbeResult
from propulse.api import app as app_module

VALID_KEY: Final = "0123456789abcdef" * 4
CLI_HEADERS: Final = {"X-ProPulse-Client": "cli"}
INFERENCE: Final = "http://inference.test:1234"

type AppBody = Callable[[FastAPI], None]
type ClientBody = Callable[[TestClient], None]


class Probe:
    """Stands in for the inference probe: records the URLs, paths and models it was asked about.

    An answering server lists every model it is asked for.
    """

    def __init__(self, answers: bool = True) -> None:
        self.answers = answers
        self.urls: list[str] = []
        self.paths: list[tuple[str, ...]] = []
        self.models: list[tuple[str, ...]] = []

    def __call__(self, url: str, paths: Sequence[str], models: Sequence[str] = ()) -> ProbeResult:
        self.urls.append(url)
        self.paths.append(tuple(paths))
        self.models.append(tuple(models))
        return ProbeResult(answered=self.answers)


class BodyServe:
    """Runs the body while the app is served, the audit sink still wired.

    ``body`` receives the app; ``client`` receives the CLI-headed ``TestClient`` the app is
    served through. Either, both or neither may be given. Every served app is recorded.
    """

    def __init__(self, body: AppBody | None = None, *, client: ClientBody | None = None) -> None:
        self.body = body
        self.client_body = client
        self.apps: list[FastAPI] = []

    def __call__(self, app: FastAPI) -> None:
        self.apps.append(app)
        with TestClient(app, headers=CLI_HEADERS) as client:
            if self.body is not None:
                self.body(app)
            if self.client_body is not None:
                self.client_body(client)


class CaptureServe:
    """Stands in for uvicorn: keeps the app so the test can drive it."""

    def __init__(self) -> None:
        self.apps: list[FastAPI] = []

    def __call__(self, app: FastAPI) -> None:
        self.apps.append(app)

    def client(self) -> TestClient:
        [app] = self.apps
        return TestClient(app)


def base_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Set the store key and point the data directory at ``tmp_path``."""
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    return tmp_path


def green_gate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """``base_env``, the CV expected in the data directory's ``inbox/``, every gate read fresh."""
    base_env(monkeypatch, tmp_path)
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)  # every gate read is fresh
    (tmp_path / "inbox").mkdir()
    return tmp_path


def inference_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """``base_env``, the CV expected at ``inbox/cv.docx`` and LM Studio at ``INFERENCE``."""
    base_env(monkeypatch, tmp_path)
    monkeypatch.setenv("PROPULSE_CV_SOURCE", str(tmp_path / "inbox" / "cv.docx"))
    monkeypatch.setenv("LMSTUDIO_BASE_URL", INFERENCE)
    return tmp_path


def drop_cv(data_dir: Path) -> Path:
    """Put a stand-in CV where ``inference_env`` expects it."""
    cv = data_dir / "inbox" / "cv.docx"
    cv.parent.mkdir(exist_ok=True)
    cv.write_bytes(b"docx")
    return cv
