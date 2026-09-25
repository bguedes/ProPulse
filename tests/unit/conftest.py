"""Unit-test isolation for the first-run gate's settings.

The host's own ``OLLAMA_BASE_URL``, ``LMSTUDIO_BASE_URL``, CV source and companion variables
never reach a test, and the CV source points at a file that does not exist, so the inference
probe stays blocked unless a test opts in.
"""

from pathlib import Path

import pytest

GATE_VARS = (
    "OLLAMA_BASE_URL",
    "LMSTUDIO_BASE_URL",
    "PROPULSE_CV_SOURCE",
    "PROPULSE_KEYCHAIN_STATUS",
    "PROPULSE_HOST_DATA_DIR",
    "PROPULSE_ANTHROPIC_API_KEY",
    "PROPULSE_IMAP_USER",
    "PROPULSE_IMAP_PASSWORD",
)


@pytest.fixture(autouse=True)
def isolated_gate_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Clear the gate variables and point the CV source at a missing file."""
    for name in GATE_VARS:
        monkeypatch.delenv(name, raising=False)
    missing = tmp_path_factory.mktemp("no-cv") / "cv.docx"
    monkeypatch.setenv("PROPULSE_CV_SOURCE", str(missing))
    return missing
