"""The append-only trigger messages and the retention cutoff, shared by migrations and the store.

Each message is what SQLite reports when the matching trigger aborts a statement. The engine's
``handle_error`` listener recognises exactly these messages and raises
:class:`propulse.ports.errors.AuditAppendOnlyViolation`; any other error passes through.
The messages carry no SQL and no row data.

``audit_log`` comes from migration ``0002``, ``audit_archive`` from migration ``0003``, and
``input_versions`` from migration ``0004``, whose messages map onto
:class:`propulse.ports.errors.InputsAppendOnlyViolation` instead, and ``cost_ledger`` from
migration ``0005``, whose messages map onto
:class:`propulse.ports.errors.CostLedgerAppendOnlyViolation`, and ``adaptations`` from
migration ``0009`` and ``adaptation_rejections`` from migration ``0016``, whose messages map
onto :class:`propulse.ports.errors.AdaptationsAppendOnlyViolation`, and ``watcher_runs`` from
migration ``0010``, whose messages map onto
:class:`propulse.ports.errors.WatcherRunsAppendOnlyViolation`, and ``job_events`` from migration
``0019``, whose messages map onto :class:`propulse.ports.errors.JobEventsAppendOnlyViolation`,
and ``answer_drafts`` from migration ``0020``, whose messages map onto
:class:`propulse.ports.errors.AnswerDraftsAppendOnlyViolation`, and ``package_snapshots`` from
migration ``0021``, whose messages map onto
:class:`propulse.ports.errors.PackageSnapshotsAppendOnlyViolation`, and
``application_transitions`` from migration ``0022``, whose messages map onto
:class:`propulse.ports.errors.ApplicationTransitionsAppendOnlyViolation`, and
``resolution_attempts`` and ``resolution_candidates`` from migration ``0023``, whose messages
map onto :class:`propulse.ports.errors.ResolutionsAppendOnlyViolation`, and ``posting_reads``
from migration ``0024``, whose messages map onto
:class:`propulse.ports.errors.PostingReadsAppendOnlyViolation`, and ``posting_match_decisions``
from migration ``0025``, whose messages map onto
:class:`propulse.ports.errors.PostingMatchDecisionsAppendOnlyViolation`, and ``careers_health``
from migration ``0026``, whose messages map onto
:class:`propulse.ports.errors.CareersHealthAppendOnlyViolation`, and ``ensemble_runs`` and
``ensemble_candidates`` from migration ``0027``, ``ensemble_fallbacks`` from migration ``0028``
and ``ensemble_overrides`` from migration ``0029``, whose messages map onto
:class:`propulse.ports.errors.EnsembleRunsAppendOnlyViolation`, and ``employer_probes`` and
``employer_declarations``, ``probe_host_backoffs`` and ``probe_runs`` from migration ``0031``,
whose messages map onto
:class:`propulse.ports.errors.EmployerRegistryAppendOnlyViolation`, and ``hidden_offers`` from
migration ``0033``, whose messages map onto
:class:`propulse.ports.errors.HiddenOffersAppendOnlyViolation`, and ``observed_forms`` from
migration ``0034``, whose messages map onto
:class:`propulse.ports.errors.ObservedFormsAppendOnlyViolation`, and ``prefills`` from migration
``0035``, whose messages map onto :class:`propulse.ports.errors.PrefillsAppendOnlyViolation`.
"""

from typing import Final

UPDATE_REJECTED: Final = "audit_log is append-only: updates are rejected"
RECENT_DELETE_REJECTED: Final = (
    "audit_log is append-only: rows younger than 90 days cannot be deleted"
)
REPLACE_REJECTED: Final = "audit_log is append-only: an id is written once"

ARCHIVE_UPDATE_REJECTED: Final = "audit_archive is append-only: updates are rejected"
ARCHIVE_DELETE_REJECTED: Final = "audit_archive is append-only: deletes are rejected"
ARCHIVE_REPLACE_REJECTED: Final = "audit_archive is append-only: an id is written once"

INPUTS_UPDATE_REJECTED: Final = "input_versions is append-only: updates are rejected"
INPUTS_DELETE_REJECTED: Final = "input_versions is append-only: deletes are rejected"
INPUTS_REPLACE_REJECTED: Final = "input_versions is append-only: a version is written once"

COST_UPDATE_REJECTED: Final = "cost_ledger is append-only: updates are rejected"
COST_DELETE_REJECTED: Final = "cost_ledger is append-only: deletes are rejected"
COST_REPLACE_REJECTED: Final = "cost_ledger is append-only: an id is written once"

CRITERIA_UPDATE_REJECTED: Final = "criteria_versions is append-only: updates are rejected"
CRITERIA_DELETE_REJECTED: Final = "criteria_versions is append-only: deletes are rejected"
CRITERIA_REPLACE_REJECTED: Final = "criteria_versions is append-only: a version is written once"

SCORES_UPDATE_REJECTED: Final = "offer_scores is append-only: updates are rejected"
SCORES_DELETE_REJECTED: Final = "offer_scores is append-only: deletes are rejected"
SCORES_REPLACE_REJECTED: Final = "offer_scores is append-only: a run is written once"

ADAPTATIONS_UPDATE_REJECTED: Final = "adaptations is append-only: updates are rejected"
ADAPTATIONS_DELETE_REJECTED: Final = "adaptations is append-only: deletes are rejected"
ADAPTATIONS_REPLACE_REJECTED: Final = "adaptations is append-only: a run is written once"

REJECTIONS_UPDATE_REJECTED: Final = "adaptation_rejections is append-only: updates are rejected"
REJECTIONS_DELETE_REJECTED: Final = "adaptation_rejections is append-only: deletes are rejected"
REJECTIONS_REPLACE_REJECTED: Final = "adaptation_rejections is append-only: a run is written once"

WATCHER_RUNS_UPDATE_REJECTED: Final = "watcher_runs is append-only: updates are rejected"
WATCHER_RUNS_DELETE_REJECTED: Final = "watcher_runs is append-only: deletes are rejected"
WATCHER_RUNS_REPLACE_REJECTED: Final = "watcher_runs is append-only: a run is written once"

JOB_EVENTS_UPDATE_REJECTED: Final = "job_events is append-only: updates are rejected"
JOB_EVENTS_DELETE_REJECTED: Final = "job_events is append-only: deletes are rejected"
JOB_EVENTS_REPLACE_REJECTED: Final = "job_events is append-only: an event is written once"

ANSWER_DRAFTS_UPDATE_REJECTED: Final = "answer_drafts is append-only: updates are rejected"
ANSWER_DRAFTS_DELETE_REJECTED: Final = "answer_drafts is append-only: deletes are rejected"
ANSWER_DRAFTS_REPLACE_REJECTED: Final = "answer_drafts is append-only: a run is written once"

PACKAGE_SNAPSHOTS_UPDATE_REJECTED: Final = "package_snapshots is append-only: updates are rejected"
PACKAGE_SNAPSHOTS_DELETE_REJECTED: Final = "package_snapshots is append-only: deletes are rejected"
PACKAGE_SNAPSHOTS_REPLACE_REJECTED: Final = (
    "package_snapshots is append-only: a version is written once"
)

TRIGGER_MESSAGES: Final = frozenset(
    {
        UPDATE_REJECTED,
        RECENT_DELETE_REJECTED,
        REPLACE_REJECTED,
        ARCHIVE_UPDATE_REJECTED,
        ARCHIVE_DELETE_REJECTED,
        ARCHIVE_REPLACE_REJECTED,
    }
)
"""The audit tables' messages, mapped onto ``AuditAppendOnlyViolation``."""

INPUTS_TRIGGER_MESSAGES: Final = frozenset(
    {INPUTS_UPDATE_REJECTED, INPUTS_DELETE_REJECTED, INPUTS_REPLACE_REJECTED}
)
"""The ``input_versions`` messages (migration ``0004``), mapped onto
``InputsAppendOnlyViolation``."""

COST_TRIGGER_MESSAGES: Final = frozenset(
    {COST_UPDATE_REJECTED, COST_DELETE_REJECTED, COST_REPLACE_REJECTED}
)
"""The ``cost_ledger`` messages (migration ``0005``), mapped onto
``CostLedgerAppendOnlyViolation``."""

SCORING_TRIGGER_MESSAGES: Final = frozenset(
    {
        CRITERIA_UPDATE_REJECTED,
        CRITERIA_DELETE_REJECTED,
        CRITERIA_REPLACE_REJECTED,
        SCORES_UPDATE_REJECTED,
        SCORES_DELETE_REJECTED,
        SCORES_REPLACE_REJECTED,
    }
)
"""The ``criteria_versions`` and ``offer_scores`` messages (migration ``0007``), mapped onto
``ScoringAppendOnlyViolation``."""

ADAPTATIONS_TRIGGER_MESSAGES: Final = frozenset(
    {
        ADAPTATIONS_UPDATE_REJECTED,
        ADAPTATIONS_DELETE_REJECTED,
        ADAPTATIONS_REPLACE_REJECTED,
        REJECTIONS_UPDATE_REJECTED,
        REJECTIONS_DELETE_REJECTED,
        REJECTIONS_REPLACE_REJECTED,
    }
)
"""The ``adaptations`` messages (migration ``0009``) and the ``adaptation_rejections`` ones
(migration ``0016``), mapped onto ``AdaptationsAppendOnlyViolation``."""

WATCHER_RUNS_TRIGGER_MESSAGES: Final = frozenset(
    {WATCHER_RUNS_UPDATE_REJECTED, WATCHER_RUNS_DELETE_REJECTED, WATCHER_RUNS_REPLACE_REJECTED}
)
"""The ``watcher_runs`` messages (migration ``0010``), mapped onto
``WatcherRunsAppendOnlyViolation``."""

JOB_EVENTS_TRIGGER_MESSAGES: Final = frozenset(
    {JOB_EVENTS_UPDATE_REJECTED, JOB_EVENTS_DELETE_REJECTED, JOB_EVENTS_REPLACE_REJECTED}
)
"""The ``job_events`` messages (migration ``0019``), mapped onto
``JobEventsAppendOnlyViolation``."""

ANSWER_DRAFTS_TRIGGER_MESSAGES: Final = frozenset(
    {ANSWER_DRAFTS_UPDATE_REJECTED, ANSWER_DRAFTS_DELETE_REJECTED, ANSWER_DRAFTS_REPLACE_REJECTED}
)
"""The ``answer_drafts`` messages (migration ``0020``), mapped onto
``AnswerDraftsAppendOnlyViolation``."""

PACKAGE_SNAPSHOTS_OFFER_REJECTED: Final = (
    "package_snapshots: the offer is not the one of the application"
)

PACKAGE_SNAPSHOTS_TRIGGER_MESSAGES: Final = frozenset(
    {
        PACKAGE_SNAPSHOTS_UPDATE_REJECTED,
        PACKAGE_SNAPSHOTS_DELETE_REJECTED,
        PACKAGE_SNAPSHOTS_REPLACE_REJECTED,
        PACKAGE_SNAPSHOTS_OFFER_REJECTED,
    }
)
"""The ``package_snapshots`` messages (migration ``0021``), mapped onto
``PackageSnapshotsAppendOnlyViolation``."""

APPLICATION_TRANSITIONS_UPDATE_REJECTED: Final = (
    "application_transitions is append-only: updates are rejected"
)
APPLICATION_TRANSITIONS_DELETE_REJECTED: Final = (
    "application_transitions is append-only: deletes are rejected"
)
APPLICATION_TRANSITIONS_REPLACE_REJECTED: Final = (
    "application_transitions is append-only: a transition is written once"
)

APPLICATION_TRANSITIONS_TRIGGER_MESSAGES: Final = frozenset(
    {
        APPLICATION_TRANSITIONS_UPDATE_REJECTED,
        APPLICATION_TRANSITIONS_DELETE_REJECTED,
        APPLICATION_TRANSITIONS_REPLACE_REJECTED,
    }
)
"""The ``application_transitions`` messages (migration ``0022``), mapped onto
``ApplicationTransitionsAppendOnlyViolation``."""

RESOLUTION_ATTEMPTS_UPDATE_REJECTED: Final = (
    "resolution_attempts is append-only: updates are rejected"
)
RESOLUTION_ATTEMPTS_DELETE_REJECTED: Final = (
    "resolution_attempts is append-only: deletes are rejected"
)
RESOLUTION_ATTEMPTS_REPLACE_REJECTED: Final = (
    "resolution_attempts is append-only: an attempt is written once"
)
RESOLUTION_CANDIDATES_UPDATE_REJECTED: Final = (
    "resolution_candidates is append-only: updates are rejected"
)
RESOLUTION_CANDIDATES_DELETE_REJECTED: Final = (
    "resolution_candidates is append-only: deletes are rejected"
)
RESOLUTION_CANDIDATES_REPLACE_REJECTED: Final = (
    "resolution_candidates is append-only: a candidate is written once"
)

RESOLUTIONS_TRIGGER_MESSAGES: Final = frozenset(
    {
        RESOLUTION_ATTEMPTS_UPDATE_REJECTED,
        RESOLUTION_ATTEMPTS_DELETE_REJECTED,
        RESOLUTION_ATTEMPTS_REPLACE_REJECTED,
        RESOLUTION_CANDIDATES_UPDATE_REJECTED,
        RESOLUTION_CANDIDATES_DELETE_REJECTED,
        RESOLUTION_CANDIDATES_REPLACE_REJECTED,
    }
)
"""The ``resolution_attempts`` and ``resolution_candidates`` messages (migration ``0023``),
mapped onto ``ResolutionsAppendOnlyViolation``."""

POSTING_READS_UPDATE_REJECTED: Final = "posting_reads is append-only: updates are rejected"
POSTING_READS_DELETE_REJECTED: Final = "posting_reads is append-only: deletes are rejected"
POSTING_READS_REPLACE_REJECTED: Final = "posting_reads is append-only: a read is written once"

POSTING_READS_TRIGGER_MESSAGES: Final = frozenset(
    {POSTING_READS_UPDATE_REJECTED, POSTING_READS_DELETE_REJECTED, POSTING_READS_REPLACE_REJECTED}
)
"""The ``posting_reads`` messages (migration ``0024``), mapped onto
``PostingReadsAppendOnlyViolation``."""

MATCH_DECISIONS_UPDATE_REJECTED: Final = (
    "posting_match_decisions is append-only: updates are rejected"
)
MATCH_DECISIONS_DELETE_REJECTED: Final = (
    "posting_match_decisions is append-only: deletes are rejected"
)
MATCH_DECISIONS_REPLACE_REJECTED: Final = (
    "posting_match_decisions is append-only: a decision is written once"
)

MATCH_DECISIONS_TRIGGER_MESSAGES: Final = frozenset(
    {
        MATCH_DECISIONS_UPDATE_REJECTED,
        MATCH_DECISIONS_DELETE_REJECTED,
        MATCH_DECISIONS_REPLACE_REJECTED,
    }
)
"""The ``posting_match_decisions`` messages (migration ``0025``), mapped onto
``PostingMatchDecisionsAppendOnlyViolation``."""

CAREERS_HEALTH_UPDATE_REJECTED: Final = "careers_health is append-only: updates are rejected"
CAREERS_HEALTH_DELETE_REJECTED: Final = "careers_health is append-only: deletes are rejected"
CAREERS_HEALTH_REPLACE_REJECTED: Final = (
    "careers_health is append-only: an observation is written once"
)

CAREERS_HEALTH_TRIGGER_MESSAGES: Final = frozenset(
    {
        CAREERS_HEALTH_UPDATE_REJECTED,
        CAREERS_HEALTH_DELETE_REJECTED,
        CAREERS_HEALTH_REPLACE_REJECTED,
    }
)
"""The ``careers_health`` messages (migration ``0026``), mapped onto
``CareersHealthAppendOnlyViolation``."""

RETENTION_CUTOFF_SQL: Final = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-90 days')"
"""The rolling 90-day cutoff, computed by SQLite itself.

The ``audit_log`` delete trigger lets a row go only when its ``inserted_at`` is before this
cutoff, and retention selects exactly those rows with the same expression, so the two can
never disagree.
"""

ENSEMBLE_RUNS_UPDATE_REJECTED: Final = "ensemble_runs is append-only: updates are rejected"
ENSEMBLE_RUNS_DELETE_REJECTED: Final = "ensemble_runs is append-only: deletes are rejected"
ENSEMBLE_RUNS_REPLACE_REJECTED: Final = "ensemble_runs is append-only: a run is written once"
ENSEMBLE_CANDIDATES_UPDATE_REJECTED: Final = (
    "ensemble_candidates is append-only: updates are rejected"
)
ENSEMBLE_CANDIDATES_DELETE_REJECTED: Final = (
    "ensemble_candidates is append-only: deletes are rejected"
)
ENSEMBLE_CANDIDATES_REPLACE_REJECTED: Final = (
    "ensemble_candidates is append-only: a candidate is written once"
)

ENSEMBLE_FALLBACKS_UPDATE_REJECTED: Final = (
    "ensemble_fallbacks is append-only: updates are rejected"
)
ENSEMBLE_FALLBACKS_DELETE_REJECTED: Final = (
    "ensemble_fallbacks is append-only: deletes are rejected"
)
ENSEMBLE_FALLBACKS_REPLACE_REJECTED: Final = (
    "ensemble_fallbacks is append-only: a fallback is written once"
)

ENSEMBLE_OVERRIDES_UPDATE_REJECTED: Final = (
    "ensemble_overrides is append-only: updates are rejected"
)
ENSEMBLE_OVERRIDES_DELETE_REJECTED: Final = (
    "ensemble_overrides is append-only: deletes are rejected"
)
ENSEMBLE_OVERRIDES_REPLACE_REJECTED: Final = (
    "ensemble_overrides is append-only: an override is written once"
)
ENSEMBLE_OVERRIDES_OFFER_REJECTED: Final = (
    "ensemble_overrides: the offer is not the one of the run or of the application"
)

ENSEMBLE_RUNS_TRIGGER_MESSAGES: Final = frozenset(
    {
        ENSEMBLE_RUNS_UPDATE_REJECTED,
        ENSEMBLE_RUNS_DELETE_REJECTED,
        ENSEMBLE_RUNS_REPLACE_REJECTED,
        ENSEMBLE_CANDIDATES_UPDATE_REJECTED,
        ENSEMBLE_CANDIDATES_DELETE_REJECTED,
        ENSEMBLE_CANDIDATES_REPLACE_REJECTED,
        ENSEMBLE_FALLBACKS_UPDATE_REJECTED,
        ENSEMBLE_FALLBACKS_DELETE_REJECTED,
        ENSEMBLE_FALLBACKS_REPLACE_REJECTED,
        ENSEMBLE_OVERRIDES_UPDATE_REJECTED,
        ENSEMBLE_OVERRIDES_DELETE_REJECTED,
        ENSEMBLE_OVERRIDES_REPLACE_REJECTED,
        ENSEMBLE_OVERRIDES_OFFER_REJECTED,
    }
)
"""The ``ensemble_runs`` and ``ensemble_candidates`` messages (migration ``0027``), the
``ensemble_fallbacks`` ones (migration ``0028``) and the ``ensemble_overrides`` ones (migration
``0029``), mapped onto ``EnsembleRunsAppendOnlyViolation``."""

EMPLOYER_PROBES_UPDATE_REJECTED: Final = "employer_probes is append-only: updates are rejected"
EMPLOYER_PROBES_DELETE_REJECTED: Final = "employer_probes is append-only: deletes are rejected"
EMPLOYER_PROBES_REPLACE_REJECTED: Final = "employer_probes is append-only: a probe is written once"
EMPLOYER_DECLARATIONS_UPDATE_REJECTED: Final = (
    "employer_declarations is append-only: updates are rejected"
)
EMPLOYER_DECLARATIONS_DELETE_REJECTED: Final = (
    "employer_declarations is append-only: deletes are rejected"
)
EMPLOYER_DECLARATIONS_REPLACE_REJECTED: Final = (
    "employer_declarations is append-only: a declaration is written once"
)

EMPLOYER_DECLARATIONS_ENTRY_REJECTED: Final = (
    "employer_declarations: a revocation names an accepted entry"
)
PROBE_BACKOFFS_UPDATE_REJECTED: Final = "probe_host_backoffs is append-only: updates are rejected"
PROBE_BACKOFFS_DELETE_REJECTED: Final = "probe_host_backoffs is append-only: deletes are rejected"
PROBE_BACKOFFS_REPLACE_REJECTED: Final = (
    "probe_host_backoffs is append-only: a back-off is written once"
)
PROBE_RUNS_UPDATE_REJECTED: Final = "probe_runs is append-only: updates are rejected"
PROBE_RUNS_DELETE_REJECTED: Final = "probe_runs is append-only: deletes are rejected"
PROBE_RUNS_REPLACE_REJECTED: Final = "probe_runs is append-only: a run is written once"
ENTRY_SITEMAPS_UPDATE_REJECTED: Final = (
    "employer_entry_sitemaps is append-only: updates are rejected"
)
ENTRY_SITEMAPS_DELETE_REJECTED: Final = (
    "employer_entry_sitemaps is append-only: deletes are rejected"
)
ENTRY_SITEMAPS_REPLACE_REJECTED: Final = (
    "employer_entry_sitemaps is append-only: a record is written once"
)
ENTRY_SITEMAPS_ENTRY_REJECTED: Final = (
    "employer_entry_sitemaps: a record names an active accepted entry and its own host"
)

HIDDEN_OFFERS_UPDATE_REJECTED: Final = "hidden_offers is append-only: updates are rejected"
HIDDEN_OFFERS_DELETE_REJECTED: Final = "hidden_offers is append-only: deletes are rejected"
HIDDEN_OFFERS_REPLACE_REJECTED: Final = "hidden_offers is append-only: a marker is written once"

NOT_FOUND_RETENTION_SQL: Final = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-30 days')"
"""Before this, a ``not_found`` probe row is past its retry window: it may be compacted."""
UNREACHABLE_RETENTION_SQL: Final = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-1 days')"
"""Before this, an ``unreachable`` probe row is past its retry window: it may be compacted."""
PROBE_RETENTION_SQL: Final = (
    f"((outcome = 'not_found' AND probed_at < {NOT_FOUND_RETENTION_SQL}) "
    f"OR (outcome = 'unreachable' AND probed_at < {UNREACHABLE_RETENTION_SQL}))"
)
"""The ``employer_probes`` rows retention may delete (migration ``0031``'s documented exception
to append-only): negative rows past their retry window, which no longer decide anything. A
proposal, a ``board_without_match`` and every younger row are never deleted. The delete trigger
and the store's compaction use this one expression, so they can never disagree."""

EMPLOYER_REGISTRY_TRIGGER_MESSAGES: Final = frozenset(
    {
        EMPLOYER_PROBES_UPDATE_REJECTED,
        EMPLOYER_PROBES_DELETE_REJECTED,
        EMPLOYER_PROBES_REPLACE_REJECTED,
        EMPLOYER_DECLARATIONS_UPDATE_REJECTED,
        EMPLOYER_DECLARATIONS_DELETE_REJECTED,
        EMPLOYER_DECLARATIONS_REPLACE_REJECTED,
        EMPLOYER_DECLARATIONS_ENTRY_REJECTED,
        PROBE_BACKOFFS_UPDATE_REJECTED,
        PROBE_BACKOFFS_DELETE_REJECTED,
        PROBE_BACKOFFS_REPLACE_REJECTED,
        PROBE_RUNS_UPDATE_REJECTED,
        PROBE_RUNS_DELETE_REJECTED,
        PROBE_RUNS_REPLACE_REJECTED,
        ENTRY_SITEMAPS_UPDATE_REJECTED,
        ENTRY_SITEMAPS_DELETE_REJECTED,
        ENTRY_SITEMAPS_REPLACE_REJECTED,
        ENTRY_SITEMAPS_ENTRY_REJECTED,
    }
)
"""The ``employer_probes``, ``employer_declarations``, ``probe_host_backoffs`` and
``probe_runs`` messages (migration ``0031``) and the ``employer_entry_sitemaps`` ones (migration
``0032``), mapped onto ``EmployerRegistryAppendOnlyViolation``."""

HIDDEN_OFFERS_TRIGGER_MESSAGES: Final = frozenset(
    {
        HIDDEN_OFFERS_UPDATE_REJECTED,
        HIDDEN_OFFERS_DELETE_REJECTED,
        HIDDEN_OFFERS_REPLACE_REJECTED,
    }
)
"""The ``hidden_offers`` messages (migration ``0033``), mapped onto
``HiddenOffersAppendOnlyViolation``."""

OBSERVED_FORMS_UPDATE_REJECTED: Final = "observed_forms is append-only: updates are rejected"
OBSERVED_FORMS_DELETE_REJECTED: Final = "observed_forms is append-only: deletes are rejected"
OBSERVED_FORMS_REPLACE_REJECTED: Final = "observed_forms is append-only: a read is written once"

OBSERVED_FORMS_TRIGGER_MESSAGES: Final = frozenset(
    {
        OBSERVED_FORMS_UPDATE_REJECTED,
        OBSERVED_FORMS_DELETE_REJECTED,
        OBSERVED_FORMS_REPLACE_REJECTED,
    }
)
"""The ``observed_forms`` messages (migration ``0034``), mapped onto
``ObservedFormsAppendOnlyViolation``."""

PREFILLS_UPDATE_REJECTED: Final = "prefills is append-only: updates are rejected"
PREFILLS_DELETE_REJECTED: Final = "prefills is append-only: deletes are rejected"
PREFILLS_REPLACE_REJECTED: Final = "prefills is append-only: a pre-fill is written once"

PREFILLS_TRIGGER_MESSAGES: Final = frozenset(
    {
        PREFILLS_UPDATE_REJECTED,
        PREFILLS_DELETE_REJECTED,
        PREFILLS_REPLACE_REJECTED,
    }
)
"""The ``prefills`` messages (migration ``0035``), mapped onto ``PrefillsAppendOnlyViolation``."""

HIDDEN_ACTION_CHECK: Final = "action IN ('hidden', 'unhidden')"
"""The ``hidden_offers.action`` check (migration ``0033``), mirrored on the ORM row."""
HIDDEN_REASON_CHECK: Final = "reason IN ('digest_chrome')"
"""The ``hidden_offers.reason`` check (migration ``0033``), mirrored on the ORM row."""
ADAPTATION_SOURCE_CHECK: Final = "source IN ('baseline', 'ensemble')"
"""The ``adaptations.source`` check (migration ``0028``), mirrored on the ORM row."""
ADAPTATION_WINNER_CHECK: Final = (
    "(ensemble_winner IS NULL OR ensemble_winner IN ('ats', 'recruiter', 'balanced')) "
    "AND ((source = 'ensemble') = "
    "(ensemble_run_id IS NOT NULL AND ensemble_winner IS NOT NULL))"
)
"""The ``adaptations.ensemble_winner`` check (migration ``0028``): a known adapter, and the
source, the run id and the winner held together; mirrored on the ORM row."""
ENSEMBLE_FALLBACK_REASON_CHECK: Final = "length(reason) BETWEEN 1 AND 700"
"""The ``ensemble_fallbacks.reason`` check (migration ``0028``), mirrored on the ORM row."""
ADAPTATION_OVERRIDDEN_CHECK: Final = (
    "ensemble_overridden IN (0, 1) AND (ensemble_overridden = 0 OR source = 'ensemble')"
)
"""The ``adaptations.ensemble_overridden`` check (migration ``0029``): a flag, set only on an
Ensemble source; mirrored on the ORM row."""
ADAPTATION_UNJUDGED_CHECK: Final = (
    "ensemble_unjudged IN (0, 1) AND "
    "(ensemble_unjudged = 0 OR (source = 'ensemble' AND ensemble_overridden = 0))"
)
"""The ``adaptations.ensemble_unjudged`` check (migration ``0029``): a flag, set only on an
Ensemble source chosen on a run without a Judge winner, never with ``ensemble_overridden``;
mirrored on the ORM row."""
