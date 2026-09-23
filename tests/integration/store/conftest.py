"""Fixtures for the store tests: a fresh key, engines on ``tmp_path`` and a statement spy."""

import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlcipher3.dbapi2
from sqlalchemy import Engine

from propulse.adapters.store import StoreSessions, build_engine
from tests.integration.store.support import Base, StatementSpy


@pytest.fixture
def key() -> str:
    return secrets.token_hex(32)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "propulse.db"


@pytest.fixture
def make_engine(db_path: Path, key: str) -> Iterator[Callable[..., Engine]]:
    """Build engines on ``db_path`` and dispose all of them at teardown."""
    engines: list[Engine] = []

    def _make(path: Path | None = None, engine_key: str | None = None, **options: int) -> Engine:
        engine = build_engine(
            db_path if path is None else path,
            key if engine_key is None else engine_key,
            **options,
        )
        engines.append(engine)
        return engine

    yield _make
    for engine in engines:
        engine.dispose()


@pytest.fixture
def engine(make_engine: Callable[..., Engine]) -> Engine:
    built = make_engine()
    Base.metadata.create_all(built)
    return built


@pytest.fixture
def sessions(engine: Engine) -> StoreSessions:
    return StoreSessions(engine)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> StatementSpy:
    """Wrap ``sqlcipher3.dbapi2.connect`` so each new connection traces its statements."""
    recorded = StatementSpy()
    real_connect = sqlcipher3.dbapi2.connect

    def _connect(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 - sqlcipher3 is untyped
        connection = real_connect(*args, **kwargs)
        statements: list[str] = []
        recorded.connections.append(statements)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlcipher3.dbapi2, "connect", _connect)
    return recorded
