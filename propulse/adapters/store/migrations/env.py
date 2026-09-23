"""Alembic environment: runs only on a connection injected from the application's keyed engine.

``propulse.adapters.store.migrate.run_migrations`` places a connection from the one keyed
engine in ``config.attributes["connection"]``. This module never builds an engine and never
reads a URL, because an engine built from a URL would create a plaintext SQLite file (AD-22).
A direct ``alembic upgrade`` and offline (``--sql``) mode are refused before anything is opened.
"""

from typing import Final

from alembic import context
from sqlalchemy.engine import Connection

from propulse.adapters.store.migrate import CONNECTION_ATTRIBUTE
from propulse.ports.errors import StoreError

REFUSAL: Final = (
    "migrations run only at boot, on the application's keyed engine: start ProPulse with "
    "`uv run python -m companion start`; direct and offline `alembic upgrade` are not supported"
)


def _injected_connection() -> Connection:
    """Return the injected keyed connection.

    Raises:
        StoreError: Alembic runs in offline mode, or no connection was injected.
    """
    if context.is_offline_mode():
        raise StoreError(REFUSAL)
    connection = context.config.attributes.get(CONNECTION_ATTRIBUTE)
    if not isinstance(connection, Connection):
        raise StoreError(REFUSAL)
    return connection


def run_migrations_online() -> None:
    """Run the pending revisions on the injected connection, in its transaction."""
    context.configure(connection=_injected_connection(), target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


run_migrations_online()
