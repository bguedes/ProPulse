"""Store adapter: the keyed engine, migrations, sessions, audit, retention, CV inputs and cost.

Imported only by ``propulse.main``. The database key arrives through the environment, so
this package never imports ``keyring``, ``playwright``, ``companion``, LangGraph or LangChain.
"""

from propulse.adapters.store.audit_log import (
    AuditArchiveRow,
    AuditLogRow,
    StoreAuditQuery,
    StoreAuditSink,
)
from propulse.adapters.store.cost_ledger import CostLedgerRow, StoreCostLedger
from propulse.adapters.store.engine import build_engine
from propulse.adapters.store.inputs import ClaimRequirementRow, InputVersionRow, StoreInputs
from propulse.adapters.store.migrate import SchemaState, run_migrations, schema_state
from propulse.adapters.store.retention import Compaction, compact_audit_log
from propulse.adapters.store.sessions import AuditSession, SqlAlchemyUnitOfWork, StoreSessions

__all__ = [
    "AuditArchiveRow",
    "AuditLogRow",
    "AuditSession",
    "ClaimRequirementRow",
    "Compaction",
    "CostLedgerRow",
    "InputVersionRow",
    "SchemaState",
    "SqlAlchemyUnitOfWork",
    "StoreAuditQuery",
    "StoreAuditSink",
    "StoreCostLedger",
    "StoreInputs",
    "StoreSessions",
    "build_engine",
    "compact_audit_log",
    "run_migrations",
    "schema_state",
]
