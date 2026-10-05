"""Store adapter: engine, migrations, sessions, audit, retention, inputs, cost, Offers, Scores.

It also holds the adaptations of story 3.1 and their rejections of story 3.4, the Watcher runs
of story 2.3, Bruno's settings of story 2.5, the generation jobs of story 3.7 and the drafted
answers and Bruno's edits of story 3.8, the frozen packages of story 3.10A, the
Applications' transitions of story 3.11, the resolution attempts of story 8.3b, the posting
reads of story 8.4a, the careers health of story 8.5, the board probes and registry
declarations of story 8.6a, the Ensemble runs of story 4.3, their overrides of story 4.5, and
the copy of the database taken before a pending migration.

Imported only by ``propulse.main``. The database key arrives through the environment, so
this package never imports ``keyring``, ``playwright``, ``companion``, LangGraph or LangChain.
"""

from propulse.adapters.store.adaptations import (
    AdaptationRow,
    RejectionRow,
    StoreAdaptations,
    StoreRejections,
)
from propulse.adapters.store.answers import (
    AnswerDraftRow,
    AnswerEditRow,
    StoreAnswerDrafts,
    StoreAnswerEdits,
)
from propulse.adapters.store.applications import ApplicationRow, StoreApplications
from propulse.adapters.store.audit_log import (
    AuditArchiveRow,
    AuditLogRow,
    StoreAuditQuery,
    StoreAuditSink,
)
from propulse.adapters.store.backup import backup_before_migration
from propulse.adapters.store.careers_health import CareersHealthRow, StoreCareersHealth
from propulse.adapters.store.cost_ledger import CostLedgerRow, StoreCostLedger
from propulse.adapters.store.criteria import CriteriaVersionRow, StoreCriteria
from propulse.adapters.store.employer_registry import (
    EmployerDeclarationRow,
    EmployerProbeRow,
    EntrySitemapsRow,
    ProbeHostBackoffRow,
    ProbeRunRow,
    StoreAuditSecret,
    StoreEmployerRegistry,
)
from propulse.adapters.store.engine import build_engine
from propulse.adapters.store.ensemble_fallbacks import (
    EnsembleFallbackRow,
    StoreEnsembleFallbacks,
)
from propulse.adapters.store.ensemble_overrides import (
    EnsembleOverrideRow,
    StoreEnsembleOverrides,
)
from propulse.adapters.store.ensemble_runs import (
    EnsembleCandidateRow,
    EnsembleRunRow,
    StoreEnsembleRuns,
)
from propulse.adapters.store.hidden_offers import StoreHiddenOffers, sweep_digest_chrome
from propulse.adapters.store.inputs import ClaimRequirementRow, InputVersionRow, StoreInputs
from propulse.adapters.store.jobs import JobEventRow, JobRow, StoreJobs
from propulse.adapters.store.match_hydrations import StoreMatchHydrations
from propulse.adapters.store.migrate import SchemaState, run_migrations, schema_state
from propulse.adapters.store.observed_forms import StoreObservedForms
from propulse.adapters.store.offers import HiddenOfferRow, OfferRow, StoreOffers
from propulse.adapters.store.ownership import (
    StoreNotWritable,
    ownership_remedy,
    store_write_refusal,
    unwritable_store,
    with_sqlite_code,
)
from propulse.adapters.store.packages import PackageSnapshotRow, StorePackageSnapshots
from propulse.adapters.store.posting_matches import PostingMatchDecisionRow, StorePostingMatches
from propulse.adapters.store.postings import PostingReadRow, StorePostingReads
from propulse.adapters.store.prefills import PrefillRow, StorePrefills
from propulse.adapters.store.resolutions import (
    ResolutionAttemptRow,
    ResolutionCandidateRow,
    StoreResolutions,
)
from propulse.adapters.store.retention import Compaction, compact_audit_log
from propulse.adapters.store.scores import OfferScoreRow, StoreScores
from propulse.adapters.store.sessions import AuditSession, SqlAlchemyUnitOfWork, StoreSessions
from propulse.adapters.store.settings import SettingRow, StoreSettings
from propulse.adapters.store.transitions import (
    ApplicationTransitionRow,
    StoreApplicationTransitions,
)
from propulse.adapters.store.watcher_runs import StoreWatcherRuns, WatcherRunRow

__all__ = [
    "AdaptationRow",
    "AnswerDraftRow",
    "AnswerEditRow",
    "ApplicationRow",
    "ApplicationTransitionRow",
    "AuditArchiveRow",
    "AuditLogRow",
    "AuditSession",
    "backup_before_migration",
    "build_engine",
    "CareersHealthRow",
    "EmployerDeclarationRow",
    "EmployerProbeRow",
    "EntrySitemapsRow",
    "ProbeHostBackoffRow",
    "ProbeRunRow",
    "StoreAuditSecret",
    "StoreEmployerRegistry",
    "ClaimRequirementRow",
    "compact_audit_log",
    "Compaction",
    "CostLedgerRow",
    "CriteriaVersionRow",
    "EnsembleCandidateRow",
    "EnsembleFallbackRow",
    "EnsembleOverrideRow",
    "EnsembleRunRow",
    "HiddenOfferRow",
    "InputVersionRow",
    "JobEventRow",
    "JobRow",
    "OfferRow",
    "OfferScoreRow",
    "ownership_remedy",
    "PackageSnapshotRow",
    "PostingMatchDecisionRow",
    "PostingReadRow",
    "PrefillRow",
    "RejectionRow",
    "ResolutionAttemptRow",
    "ResolutionCandidateRow",
    "run_migrations",
    "schema_state",
    "SchemaState",
    "SettingRow",
    "SqlAlchemyUnitOfWork",
    "store_write_refusal",
    "StoreAdaptations",
    "StoreAnswerDrafts",
    "StoreAnswerEdits",
    "StoreApplications",
    "StoreApplicationTransitions",
    "StoreAuditQuery",
    "StoreAuditSink",
    "StoreCareersHealth",
    "StoreCostLedger",
    "StoreCriteria",
    "StoreEnsembleFallbacks",
    "StoreEnsembleOverrides",
    "StoreEnsembleRuns",
    "StoreHiddenOffers",
    "StoreObservedForms",
    "StoreInputs",
    "StoreJobs",
    "StoreNotWritable",
    "StoreOffers",
    "StorePackageSnapshots",
    "StoreMatchHydrations",
    "StorePostingMatches",
    "StorePostingReads",
    "StorePrefills",
    "StoreRejections",
    "StoreResolutions",
    "StoreScores",
    "StoreSessions",
    "StoreSettings",
    "StoreWatcherRuns",
    "sweep_digest_chrome",
    "unwritable_store",
    "WatcherRunRow",
    "with_sqlite_code",
]
