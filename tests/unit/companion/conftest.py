"""Companion fixtures: an in-memory keyring replaces the OS keychain for every test here."""

from collections.abc import Callable, Iterator
from pathlib import Path

import keyring.core
import pytest
from keyring.backend import KeyringBackend
from keyring_double import MemoryKeyring

from companion import keys, launcher

type AllowBackend = Callable[[type[KeyringBackend]], None]


@pytest.fixture(autouse=True)
def allow_backend(monkeypatch: pytest.MonkeyPatch) -> AllowBackend:
    """Extend the OS-keychain allowlist for a test double, for this test only."""

    def allow(kind: type[KeyringBackend]) -> None:
        name = f"{kind.__module__}.{kind.__qualname__}"
        monkeypatch.setattr(keys, "SAFE_BACKENDS", keys.SAFE_BACKENDS | {name})

    allow(MemoryKeyring)
    return allow


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    backend = MemoryKeyring()
    monkeypatch.setattr(keyring.core, "_keyring_backend", backend)
    yield backend


@pytest.fixture(autouse=True)
def default_host_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Point the platformdirs default at a throwaway directory, so no test writes to the host."""
    target = tmp_path_factory.mktemp("platformdirs") / "ProPulse"
    monkeypatch.setattr(launcher, "default_host_data_dir", lambda: target)
    return target
