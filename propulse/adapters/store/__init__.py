"""Store adapter: the keyed SQLCipher engine, repositories, unit of work, audit session.

Imported only by ``propulse.main``. The database key arrives through the environment, so
this package never imports ``keyring``, ``playwright``, ``companion``, LangGraph or LangChain.
"""

from propulse.adapters.store.engine import build_engine
from propulse.adapters.store.sessions import AuditSession, SqlAlchemyUnitOfWork, StoreSessions

__all__ = ["AuditSession", "SqlAlchemyUnitOfWork", "StoreSessions", "build_engine"]
