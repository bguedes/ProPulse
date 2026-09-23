"""Store adapter: the keyed engine, migrations, unit of work, audit session and audit sink.

Imported only by ``propulse.main``. The database key arrives through the environment, so
this package never imports ``keyring``, ``playwright``, ``companion``, LangGraph or LangChain.
"""

from propulse.adapters.store.audit_log import AuditLogRow, StoreAuditSink
from propulse.adapters.store.engine import build_engine
from propulse.adapters.store.migrate import run_migrations
from propulse.adapters.store.sessions import AuditSession, SqlAlchemyUnitOfWork, StoreSessions

__all__ = [
    "AuditLogRow",
    "AuditSession",
    "SqlAlchemyUnitOfWork",
    "StoreAuditSink",
    "StoreSessions",
    "build_engine",
    "run_migrations",
]
