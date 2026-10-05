"""The one keyed SQLCipher engine (AD-13, AD-14).

Every DBAPI connection is opened by :func:`_open_keyed`, the engine's ``creator``, which keys
it before SQLAlchemy ever sees it. Keying in the creator, rather than in a ``connect`` event
listener, matters: SQLAlchemy runs its ``first_connect`` initialisation before ``connect``
listeners, so a listener would let unkeyed statements reach the file.

Transactions follow SQLAlchemy's documented pysqlite recipe: once the keyed setup is done, the
driver's own transaction handling is switched off (``isolation_level = None``) and the engine
emits ``BEGIN`` itself on every transaction start. Without it the driver runs DDL outside any
transaction, so a failed migration would leave half its schema behind.
"""

from pathlib import Path
from typing import Any, Final

import sqlcipher3.dbapi2
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import URL, ExceptionContext

from propulse.adapters.store.append_only import (
    ADAPTATIONS_TRIGGER_MESSAGES,
    ANSWER_DRAFTS_TRIGGER_MESSAGES,
    APPLICATION_TRANSITIONS_TRIGGER_MESSAGES,
    CAREERS_HEALTH_TRIGGER_MESSAGES,
    COST_TRIGGER_MESSAGES,
    EMPLOYER_REGISTRY_TRIGGER_MESSAGES,
    ENSEMBLE_RUNS_TRIGGER_MESSAGES,
    HIDDEN_OFFERS_TRIGGER_MESSAGES,
    INPUTS_TRIGGER_MESSAGES,
    JOB_EVENTS_TRIGGER_MESSAGES,
    MATCH_DECISIONS_TRIGGER_MESSAGES,
    OBSERVED_FORMS_TRIGGER_MESSAGES,
    PACKAGE_SNAPSHOTS_TRIGGER_MESSAGES,
    POSTING_READS_TRIGGER_MESSAGES,
    PREFILLS_TRIGGER_MESSAGES,
    RESOLUTIONS_TRIGGER_MESSAGES,
    SCORING_TRIGGER_MESSAGES,
    TRIGGER_MESSAGES,
    WATCHER_RUNS_TRIGGER_MESSAGES,
)
from propulse.config.settings import DB_KEY_PATTERN
from propulse.ports.errors import (
    AdaptationsAppendOnlyViolation,
    AnswerDraftsAppendOnlyViolation,
    ApplicationTransitionsAppendOnlyViolation,
    AuditAppendOnlyViolation,
    CareersHealthAppendOnlyViolation,
    CostLedgerAppendOnlyViolation,
    EmployerRegistryAppendOnlyViolation,
    EnsembleRunsAppendOnlyViolation,
    HiddenOffersAppendOnlyViolation,
    InputsAppendOnlyViolation,
    JobEventsAppendOnlyViolation,
    ObservedFormsAppendOnlyViolation,
    PackageSnapshotsAppendOnlyViolation,
    PostingMatchDecisionsAppendOnlyViolation,
    PostingReadsAppendOnlyViolation,
    PrefillsAppendOnlyViolation,
    ResolutionsAppendOnlyViolation,
    ScoringAppendOnlyViolation,
    StoreKeyRejected,
    StoreUnavailable,
    WatcherRunsAppendOnlyViolation,
)

CIPHER_COMPATIBILITY: Final = "PRAGMA cipher_compatibility = 4"
# SQLCipher logs a wrong key's "hmac check failed" on stderr; the typed error names it instead.
CIPHER_LOG_LEVEL: Final = "PRAGMA cipher_log_level = NONE"
BUSY_TIMEOUT_MS: Final = 5000
PROBE_SQL: Final = "SELECT count(*) FROM sqlite_master"
WAL_SQL: Final = "PRAGMA journal_mode=WAL"
JOURNAL_MODE_SQL: Final = "PRAGMA journal_mode"
FOREIGN_KEYS_SQL: Final = "PRAGMA foreign_keys=ON"
QUERY_ONLY_SQL: Final = "PRAGMA query_only = 1"
WAL: Final = "wal"
BEGIN_SQL: Final = "BEGIN"
BEGIN_IMMEDIATE_SQL: Final = "BEGIN IMMEDIATE"
BEGIN_MODE_OPTION: Final = "propulse_begin_mode"
"""The connection execution option that asks :func:`_emit_begin` for another begin mode."""
IMMEDIATE: Final = "IMMEDIATE"

_KEY_MALFORMED: Final = "the database key must be 64 hexadecimal characters"
_KEY_REJECTED: Final = "the database key was rejected, or the file is not a SQLCipher database"
_CANNOT_OPEN: Final = "the database file could not be opened"
_SETUP_FAILED: Final = "the database connection could not be set up"


def key_statement(key: str) -> str:
    """Build the raw-key ``PRAGMA key`` statement; ``key`` is already validated as hex.

    Args:
        key: The raw key: 64 hexadecimal characters.

    Returns:
        ``PRAGMA key = "x'<key>'"``, which SQLCipher applies without a KDF.
    """
    return f"PRAGMA key = \"x'{key}'\""


def _open_keyed(db_path: Path, key: str, busy_timeout_ms: int, read_only: bool = False) -> Any:  # noqa: ANN401 - sqlcipher3 is untyped
    """Open a DBAPI connection, key it, probe it and switch it to WAL (read-only: check it).

    Args:
        db_path: The database file.
        key: The raw key: 64 hexadecimal characters.
        busy_timeout_ms: How long a statement waits on another connection's lock.
        read_only: Refuse every write on this connection, after the setup statements. The
            journal mode is then only read, never set, so opening writes nothing to the file.

    Returns:
        A keyed ``sqlcipher3`` connection with WAL and foreign keys enabled, and the driver's
        implicit transaction handling switched off; with ``read_only``, ``query_only`` too.

    Raises:
        StoreKeyRejected: The key does not open the file, or it is not a SQLCipher database.
        StoreUnavailable: The file cannot be opened or read, or WAL was refused; read-only,
            the file is not already in WAL journal mode (an empty file, for one).
    """
    try:
        connection = sqlcipher3.dbapi2.connect(str(db_path), check_same_thread=False)
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_CANNOT_OPEN) from err
    try:
        _set_key(connection, key)
        _set_busy_timeout(connection, busy_timeout_ms)
        _probe(connection)
        if read_only:
            _require_wal(connection)
        else:
            _enable_wal(connection)
        _enable_foreign_keys(connection)
        if read_only:
            _enable_query_only(connection)
        connection.isolation_level = None  # SQLAlchemy emits BEGIN itself, see _emit_begin
    except BaseException as err:
        _close_quietly(connection, err)
        raise
    return connection


def _set_key(connection: Any, key: str) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Key the connection, pin the cipher parameters and silence SQLCipher's own log.

    Nothing runs before the key. Without the log level, a wrong key would print SQLCipher's
    ``hmac check failed`` lines on stderr ahead of the one remedy line.
    """
    try:
        connection.execute(key_statement(key))
        connection.execute(CIPHER_COMPATIBILITY)
        connection.execute(CIPHER_LOG_LEVEL)
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_SETUP_FAILED) from err


def _set_busy_timeout(connection: Any, busy_timeout_ms: int) -> None:  # noqa: ANN401
    """Bound how long a statement waits on another connection's lock."""
    try:
        connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_SETUP_FAILED) from err


def _probe(connection: Any) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Read the schema once, which fails unless the key opens the file."""
    try:
        connection.execute(PROBE_SQL).fetchone()
    except sqlcipher3.dbapi2.OperationalError as err:
        raise StoreUnavailable("the database file could not be read") from err
    except sqlcipher3.dbapi2.DatabaseError as err:
        raise StoreKeyRejected(_KEY_REJECTED) from err


def _enable_wal(connection: Any) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Switch the connection to WAL, or fail when the file refuses it."""
    try:
        row = connection.execute(WAL_SQL).fetchone()
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable("the database refused WAL journal mode") from err
    mode = str(row[0]).lower() if row else ""
    if mode != WAL:
        raise StoreUnavailable(f"the database refused WAL journal mode (got {mode!r})")


def _require_wal(connection: Any) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Read the journal mode without changing it, and fail unless it is already WAL.

    Setting WAL would write the header of an empty file and create ``-wal``/``-shm``: a reader
    must leave the file exactly as it found it.
    """
    try:
        row = connection.execute(JOURNAL_MODE_SQL).fetchone()
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_SETUP_FAILED) from err
    mode = str(row[0]).lower() if row else ""
    if mode != WAL:
        raise StoreUnavailable(f"the database is not in WAL journal mode (got {mode!r})")


def _enable_foreign_keys(connection: Any) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Enforce foreign keys on this connection."""
    try:
        connection.execute(FOREIGN_KEYS_SQL)
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_SETUP_FAILED) from err


def _enable_query_only(connection: Any) -> None:  # noqa: ANN401 - sqlcipher3 is untyped
    """Make SQLite refuse every write on this connection."""
    try:
        connection.execute(QUERY_ONLY_SQL)
    except sqlcipher3.dbapi2.Error as err:
        raise StoreUnavailable(_SETUP_FAILED) from err


def _close_quietly(connection: Any, primary: BaseException) -> None:  # noqa: ANN401
    """Close a connection whose setup failed, without masking the setup failure."""
    try:
        connection.close()
    except sqlcipher3.dbapi2.Error:
        primary.add_note("closing the half-open database connection also failed")


def _emit_begin(connection: Connection) -> None:
    """``begin`` listener: open a real SQLite transaction, so DDL is transactional too.

    A connection whose execution options set :data:`BEGIN_MODE_OPTION` to ``IMMEDIATE`` opens
    it with ``BEGIN IMMEDIATE``, taking the write lock up front: a writer then never has to
    upgrade a read lock that another writer's commit would invalidate.
    """
    immediate = connection.get_execution_options().get(BEGIN_MODE_OPTION) == IMMEDIATE
    connection.exec_driver_sql(BEGIN_IMMEDIATE_SQL if immediate else BEGIN_SQL)


def _raise_append_only_violation(context: ExceptionContext) -> None:
    """``handle_error`` listener: turn an append-only trigger abort into a typed store error.

    Only the append-only trigger messages of ``audit_log``, ``audit_archive``,
    ``input_versions``, ``cost_ledger``, ``criteria_versions``, ``offer_scores``,
    ``adaptations``, ``adaptation_rejections``, ``watcher_runs``, ``job_events``,
    ``answer_drafts``, ``package_snapshots``, ``application_transitions``,
    ``resolution_attempts``, ``resolution_candidates``, ``posting_reads``,
    ``posting_match_decisions`` and ``careers_health`` are recognised;
    every other error passes through untouched. The raised error carries the trigger's message,
    which holds no SQL and no row data. SQLAlchemy builds its SQL-bearing wrapper before calling
    this listener, but does not chain it to the raised error: the chain holds only the bare
    driver error, whose text is that same trigger message.

    Raises:
        AuditAppendOnlyViolation: An audit table's append-only trigger aborted the statement.
        InputsAppendOnlyViolation: The ``input_versions`` trigger aborted the statement.
        CostLedgerAppendOnlyViolation: The ``cost_ledger`` trigger aborted the statement.
        ScoringAppendOnlyViolation: A ``criteria_versions`` or ``offer_scores`` trigger aborted
            the statement.
        AdaptationsAppendOnlyViolation: An ``adaptations`` or ``adaptation_rejections``
            trigger aborted the statement.
        WatcherRunsAppendOnlyViolation: A ``watcher_runs`` trigger aborted the statement.
        JobEventsAppendOnlyViolation: A ``job_events`` trigger aborted the statement.
        AnswerDraftsAppendOnlyViolation: An ``answer_drafts`` trigger aborted the statement.
        PackageSnapshotsAppendOnlyViolation: A ``package_snapshots`` trigger aborted the
            statement.
        ApplicationTransitionsAppendOnlyViolation: An ``application_transitions`` trigger
            aborted the statement.
        ResolutionsAppendOnlyViolation: A ``resolution_attempts`` or ``resolution_candidates``
            trigger aborted the statement.
        PostingReadsAppendOnlyViolation: A ``posting_reads`` trigger aborted the statement.
        PostingMatchDecisionsAppendOnlyViolation: A ``posting_match_decisions`` trigger
            aborted the statement.
        CareersHealthAppendOnlyViolation: A ``careers_health`` trigger aborted the statement.
        EnsembleRunsAppendOnlyViolation: An ``ensemble_runs`` or ``ensemble_candidates``
            trigger aborted the statement.
        EmployerRegistryAppendOnlyViolation: An ``employer_probes`` or
            ``employer_declarations`` trigger aborted the statement.
        HiddenOffersAppendOnlyViolation: A ``hidden_offers`` trigger aborted the statement.
        ObservedFormsAppendOnlyViolation: An ``observed_forms`` trigger aborted the
            statement.
        PrefillsAppendOnlyViolation: A ``prefills`` trigger aborted the statement.
    """
    original = context.original_exception
    if isinstance(original, sqlcipher3.dbapi2.IntegrityError):
        message = str(original)
        if message in TRIGGER_MESSAGES:
            raise AuditAppendOnlyViolation(message)
        if message in INPUTS_TRIGGER_MESSAGES:
            raise InputsAppendOnlyViolation(message)
        if message in COST_TRIGGER_MESSAGES:
            raise CostLedgerAppendOnlyViolation(message)
        if message in SCORING_TRIGGER_MESSAGES:
            raise ScoringAppendOnlyViolation(message)
        if message in ADAPTATIONS_TRIGGER_MESSAGES:
            raise AdaptationsAppendOnlyViolation(message)
        if message in WATCHER_RUNS_TRIGGER_MESSAGES:
            raise WatcherRunsAppendOnlyViolation(message)
        if message in JOB_EVENTS_TRIGGER_MESSAGES:
            raise JobEventsAppendOnlyViolation(message)
        if message in ANSWER_DRAFTS_TRIGGER_MESSAGES:
            raise AnswerDraftsAppendOnlyViolation(message)
        if message in PACKAGE_SNAPSHOTS_TRIGGER_MESSAGES:
            raise PackageSnapshotsAppendOnlyViolation(message)
        if message in APPLICATION_TRANSITIONS_TRIGGER_MESSAGES:
            raise ApplicationTransitionsAppendOnlyViolation(message)
        if message in RESOLUTIONS_TRIGGER_MESSAGES:
            raise ResolutionsAppendOnlyViolation(message)
        if message in POSTING_READS_TRIGGER_MESSAGES:
            raise PostingReadsAppendOnlyViolation(message)
        if message in MATCH_DECISIONS_TRIGGER_MESSAGES:
            raise PostingMatchDecisionsAppendOnlyViolation(message)
        if message in CAREERS_HEALTH_TRIGGER_MESSAGES:
            raise CareersHealthAppendOnlyViolation(message)
        if message in ENSEMBLE_RUNS_TRIGGER_MESSAGES:
            raise EnsembleRunsAppendOnlyViolation(message)
        if message in EMPLOYER_REGISTRY_TRIGGER_MESSAGES:
            raise EmployerRegistryAppendOnlyViolation(message)
        if message in HIDDEN_OFFERS_TRIGGER_MESSAGES:
            raise HiddenOffersAppendOnlyViolation(message)
        if message in OBSERVED_FORMS_TRIGGER_MESSAGES:
            raise ObservedFormsAppendOnlyViolation(message)
        if message in PREFILLS_TRIGGER_MESSAGES:
            raise PrefillsAppendOnlyViolation(message)


def build_engine(
    db_path: Path, key: str, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS, read_only: bool = False
) -> Engine:
    """Build the store's engine; the only engine construction in the codebase.

    No connection is opened here: the first one is opened, and keyed, on first use.

    Args:
        db_path: The database file; created on first connect if missing.
        key: The raw database key: 64 hexadecimal characters. No KDF is applied.
        busy_timeout_ms: How long a statement waits on another connection's lock before
            failing with ``StoreUnavailable``; a non-negative integer.
        read_only: Every connection only reads the journal mode, refusing a file not already
            in WAL, and also runs ``PRAGMA query_only = 1`` after its setup statements, so
            SQLite refuses any write; for the read-only commands' reader.

    Returns:
        An engine whose every pooled connection is keyed before any other statement.

    Raises:
        StoreKeyRejected: The key is not 64 hexadecimal characters.
        ValueError: ``busy_timeout_ms`` is negative.
    """
    if DB_KEY_PATTERN.fullmatch(key) is None:
        raise StoreKeyRejected(_KEY_MALFORMED)
    if busy_timeout_ms < 0:
        raise ValueError("busy_timeout_ms must not be negative")

    def creator() -> Any:  # noqa: ANN401 - sqlcipher3 is untyped
        return _open_keyed(db_path, key, busy_timeout_ms, read_only)

    engine = create_engine(
        URL.create("sqlite+pysqlite", database=str(db_path)),
        module=sqlcipher3.dbapi2,
        creator=creator,
    )
    event.listen(engine, "begin", _emit_begin)
    event.listen(engine, "handle_error", _raise_append_only_violation)
    return engine
