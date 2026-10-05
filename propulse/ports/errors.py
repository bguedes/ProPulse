"""Typed errors that adapters raise across the ports boundary.

Messages never carry a secret: no database key, no credential, no user data.
"""

from propulse.domain.cost import format_eur


class StoreError(Exception):
    """Base error for every failure of the encrypted store."""


class StoreKeyRejected(StoreError):  # noqa: N818 - name fixed by the spec
    """The key does not open the database, or the file is not a SQLCipher database."""


class StoreUnavailable(StoreError):  # noqa: N818 - name fixed by the spec
    """The store cannot be used: WAL was refused, or the file could not be read or written."""


class StoreMigrationFailed(StoreError):  # noqa: N818 - named like its siblings
    """A schema revision failed while upgrading the store; its transaction was rolled back."""


class StoreBackupFailed(StoreUnavailable):  # noqa: N818 - named like its siblings
    """The database could not be copied before a pending migration, so none was run."""


class AuditAppendOnlyViolation(StoreError):  # noqa: N818 - name fixed by the spec
    """The database refused a write to ``audit_log`` or ``audit_archive``.

    That is a change to a recent ``audit_log`` row or to any ``audit_archive`` row, or an
    ``INSERT OR REPLACE`` of an existing id in either table.
    """


class InputsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its audit sibling
    """The database refused to change or delete an ``input_versions`` row."""


class CostLedgerAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a ``cost_ledger`` row."""


class ScoringAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a ``criteria_versions`` or ``offer_scores`` row."""


class AdaptationsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete an ``adaptations`` row."""


class InputsError(Exception):
    """Base error for the CV import and the claims it yields.

    Messages name a file name or a count, never CV content.
    """


class DocumentUnreadable(InputsError):  # noqa: N818 - name fixed by the spec
    """A source document has an unsupported suffix, is too large, or could not be read."""


class CvNotFaithful(InputsError):  # noqa: N818 - name fixed by the spec
    """The model's CV holds strings that are not in the source, even after one re-ask.

    Attributes:
        unsupported: The offending strings, for Bruno's eyes only: never logged or audited.
    """

    def __init__(self, unsupported: list[str]) -> None:
        """Build the error; the message carries the count only."""
        super().__init__(f"{len(unsupported)} strings are not in the source CV")
        self.unsupported = tuple(unsupported)


class AmbiguousSource(InputsError):  # noqa: N818 - named like its siblings
    """Both ``inbox/cv.docx`` and ``inbox/cv.pdf`` exist; one would stay behind in plaintext."""


class ImportInProgress(InputsError):  # noqa: N818 - named like its siblings
    """Another CV import is running; imports run one at a time."""


class DraftNotFound(InputsError):  # noqa: N818 - name fixed by the spec
    """No pending import has this draft id: it expired, was confirmed, or never existed."""


class NoCvImported(InputsError):  # noqa: N818 - name fixed by the spec
    """No CV version has been imported yet."""


class ClaimNotFound(InputsError):  # noqa: N818 - name fixed by the spec
    """The current CV version has no claim with this fingerprint."""


class LlmError(Exception):
    """Base error for every failure of a model call.

    Messages name the role, provider, model or HTTP status, never a prompt or an output.
    """


class LlmUnavailable(LlmError):  # noqa: N818 - name fixed by the spec
    """No answer could be obtained: no server, a timeout, a refused request or no cloud key.

    Attributes:
        transient: ``True`` when trying again may succeed (a timeout, a connection error, a
            429 or a 5xx); ``False`` when it cannot (a missing key, another 4xx).
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        """Build the error from a displayable message and whether a retry may help."""
        super().__init__(message)
        self.transient = transient


class LlmBudgetSpent(LlmUnavailable):  # noqa: N818 - named like its parent
    """The call's whole budget was spent before an answer came; always transient.

    Every handler of :class:`LlmUnavailable` handles it too; the type only lets a caller that
    owns the budget name its own remedy.

    Attributes:
        budget_s: The call's budget, in seconds.
    """

    def __init__(self, message: str, *, budget_s: float) -> None:
        """Build the error from a displayable message and the budget that was spent."""
        super().__init__(message, transient=True)
        self.budget_s = budget_s


class LlmSchemaViolation(LlmError):  # noqa: N818 - name fixed by the spec
    """The model answered, but not with JSON matching the schema; truncation included."""


class LlmRefused(LlmUnavailable):  # noqa: N818 - name fixed by the spec
    """The model refused to answer; the stage degrades instead of being rerouted."""

    def __init__(self, message: str) -> None:
        """Build the error; a refusal is never transient."""
        super().__init__(message, transient=False)


class CostCapExceeded(LlmError):  # noqa: N818 - name fixed by the spec
    """The cloud call was refused before it was sent: it could overshoot the monthly cap.

    Never retried and never rerouted. All amounts are integer micro-euros.

    Attributes:
        month_to_date: What the month has committed: the ledger's spend, the entries not yet
            written and the open reservations.
        projection: The upper bound of the refused call.
        cap: The monthly cap.
    """

    def __init__(self, *, month_to_date: int, projection: int, cap: int) -> None:
        """Build the error; the message names the three amounts in EUR."""
        super().__init__(
            f"the monthly cost cap would be exceeded: {format_eur(month_to_date)} committed "
            f"this month (spent, unrecorded and reserved) plus {format_eur(projection)} "
            f"projected is over the {format_eur(cap)} cap: "
            "edit monthly_cap_eur in propulse/config/pricing.toml, then restart with "
            "`uv run python -m companion start` (which rebuilds the image)"
        )
        self.month_to_date = month_to_date
        self.projection = projection
        self.cap = cap


class OfferError(Exception):
    """Base error for adding and reading Offers.

    Messages name a field or an id, never Offer text.
    """


class OfferNotFound(OfferError):  # noqa: N818 - name fixed by the spec
    """No Offer has this id or number."""


class OfferHidden(OfferError):  # noqa: N818 - named like its siblings
    """The Offer is hidden as digest chrome (QF-1): it cannot be hydrated nor generated for."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the Offer and the command that shows it again."""
        super().__init__(
            f"Offer #{display_no} is hidden as a line of a digest's layout: "
            f"`offer unhide {display_no}` shows it again"
        )


class OfferIsDigestChrome(OfferError):  # noqa: N818 - named like its siblings
    """A manual Offer's title and company are both lines of a digest's layout (QF-1)."""

    def __init__(self) -> None:
        """Build the error; the message says what to type instead."""
        super().__init__(
            "the title and the company are both lines of a job-alert digest's layout, not an "
            "Offer: type the job's own title and company"
        )


class OfferInputInvalid(OfferError):  # noqa: N818 - named like its siblings
    """A manual Offer's field is missing, malformed or too long.

    Attributes:
        field: The offending field: ``url``, ``title``, ``company``, ``location`` or ``text``.
    """

    def __init__(self, field: str, reason: str) -> None:
        """Build the error; the message is ``<field>: <reason>``."""
        super().__init__(f"{field}: {reason}")
        self.field = field


class ScoringError(Exception):
    """Base error for Bruno's criteria and the Scorer's preconditions.

    Messages name a field or a command, never Offer or CV text.
    """


class CriteriaMissing(ScoringError):  # noqa: N818 - name fixed by the spec
    """No criteria are stored yet, so nothing can be scored."""

    def __init__(self) -> None:
        """Build the error; the message names the command that stores them."""
        super().__init__(
            "no scoring criteria are stored: pipe a TOML file (see criteria.example.toml) to "
            "`uv run python -m companion criteria set`"
        )


class CriteriaInvalid(ScoringError):  # noqa: N818 - named like OfferInputInvalid
    """The criteria are not valid; nothing was stored.

    Attributes:
        field: The offending field, or ``criteria`` for the whole document.
    """

    def __init__(self, field: str, reason: str) -> None:
        """Build the error; the message is ``<field>: <reason>``."""
        super().__init__(f"{field}: {reason}")
        self.field = field


class AdaptationError(Exception):
    """Base error for adapting a CV to an Offer and exporting it (story 3.1).

    Messages name an Offer number and a command, never Offer or CV text. Two subclasses,
    :class:`GenerationRunning` and :class:`AnswersStale`, are raised only by
    ``OfferPackage.package`` (Copy Package), never on a stage path.
    """


class OfferNotHydrated(AdaptationError):  # noqa: N818 - named like its siblings
    """The Offer's full text is missing: its hydration is ``snippet_only`` or it has no text."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the command that hydrates it."""
        super().__init__(
            f"Offer #{display_no} has only a snippet: confirm the posting found for it in the "
            f"app, or paste its full text with "
            f"`uv run python -m companion offer hydrate {display_no}`, before adapting"
        )


class OfferNotScored(AdaptationError):  # noqa: N818 - named like its siblings
    """The Offer has no Score yet, so it has no ``target_language``."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the command that scores it."""
        super().__init__(
            f"Offer #{display_no} is not scored yet: run "
            f"`uv run python -m companion offer score {display_no}`"
        )


class NotAdapted(AdaptationError):  # noqa: N818 - named like its siblings
    """The Offer has no adapted CV yet, so there is nothing to export."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the command that adapts it."""
        super().__init__(
            f"Offer #{display_no} has no adapted CV yet: run "
            f"`uv run python -m companion offer adapt {display_no}`"
        )


class ExportFailed(AdaptationError):  # noqa: N818 - named like its siblings
    """The adapted CV could not be rendered or written; no block was assembled."""


class AdaptationStale(AdaptationError):  # noqa: N818 - named like its siblings
    """The Offer's adaptations were built from another CV version or another target language."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the command that adapts it again."""
        super().__init__(
            f"Offer #{display_no}'s adapted CV is out of date (a new CV version or another "
            f"target language): run `uv run python -m companion offer adapt {display_no}`"
        )


class AdaptationRejected(AdaptationError):  # noqa: N818 - named like its siblings
    """The Offer's latest adaptation of the current inputs was rejected (stories 3.4, 3.6).

    Its last attempt failed the claim check, the language check or both, which ``claims`` and
    ``language`` record. A rejection is never exported; the message names the checks, the
    package page and the command that retries, never a claim.
    """

    def __init__(self, display_no: int, *, claims: bool = True, language: bool = False) -> None:
        """Build the error; the message names the page and the command that adapts again.

        Args:
            display_no: The Offer's number.
            claims: The rejected attempt failed the claim check.
            language: The rejected attempt failed the language check.
        """
        self.claims = claims or not language
        self.language = language
        checks = ["the claim check"] if self.claims else []
        if language:
            checks.append("the language check")
        check = " and ".join(checks)
        super().__init__(
            f"Offer #{display_no}'s adapted CV failed {check} and cannot be exported: "
            f"see /offers/{display_no}/package, then run "
            f"`uv run python -m companion offer adapt {display_no} --force`"
        )


class GenerationRunning(AdaptationError):  # noqa: N818 - named like its siblings
    """A generation job of the Offer is queued or running, so its package is changing.

    Raised only by ``OfferPackage.package`` (Epic 3 retro, S2), never on a stage path.
    """

    def __init__(self, display_no: int) -> None:
        """Build the error; the message tells Bruno to wait for the job, then copy."""
        super().__init__(
            f"Offer #{display_no}'s CV and answers are being generated: wait for the "
            "generation to finish, then copy the package"
        )


class EnsembleBusy(AdaptationError):  # noqa: N818 - named like its siblings
    """An Ensemble run of the Offer is already in progress (story 4.1); none is started."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message tells Bruno to wait for the run, then try again."""
        super().__init__(
            f"the Ensemble is already running on Offer #{display_no}: wait for it to finish, "
            f"then run `uv run python -m companion offer ensemble {display_no}` again"
        )


class EstimateUnavailable(AdaptationError):  # noqa: N818 - named like its siblings
    """One Ensemble run's cost cannot be projected (story 4.6): no pricing for a hosted row.

    A forced re-run whose plan reaches a hosted model is then refused, nothing run; a plan
    that stays on local models runs unchecked, as a local call is never blocked.
    """


class AnswersStale(AdaptationError):  # noqa: N818 - named like its siblings
    """An asked answer shows a draft made for another language or other questions.

    Raised only by ``OfferPackage.package`` (Epic 3 retro, S2), never on a stage path.
    """

    def __init__(self, display_no: int) -> None:
        """Build the error; the message tells Bruno to regenerate or edit the answers first."""
        super().__init__(
            f"Offer #{display_no}'s answers were drafted for another language or other "
            "questions: regenerate the answers, or edit them, then copy the package"
        )


class WatcherRunsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a ``watcher_runs`` row."""


class JobEventsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a ``job_events`` row (story 3.7)."""


class AnswerDraftsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete an ``answer_drafts`` row (story 3.8)."""


class PackageSnapshotsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a ``package_snapshots`` row (story 3.10A)."""


class PackageVersionTaken(StoreError):  # noqa: N818 - named like the other refusals
    """Another copy froze this package version of the Application first (story 3.10A)."""


class ApplicationTransitionsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete an ``application_transitions`` row (story 3.11)."""


class NotFrozen(Exception):  # noqa: N818 - named like the other refusals
    """No package of the Application is frozen, so it cannot be marked submitted (story 3.11)."""

    def __init__(self) -> None:
        """Build the error; the message names the remedy."""
        super().__init__(
            "no package of this Application is frozen: run Copy Package before marking it submitted"
        )


class PackageChanged(Exception):  # noqa: N818 - named like the other refusals
    """The version Bruno sent is not the latest frozen one (Epic 3 retro, S4).

    Attributes:
        sent: The version the mark named: the one the Brief showed as last copied.
        latest: The Application's latest frozen version.
    """

    def __init__(self, sent: int, latest: int) -> None:
        """Build the error; the message names both versions and the remedy."""
        self.sent = sent
        self.latest = latest
        super().__init__(
            f"the latest frozen package is v{latest}, not v{sent}: "
            "copy the package again, paste it, then mark it submitted"
        )


class AnswerFieldNotFound(OfferError):  # noqa: N818 - named like OfferNotFound
    """The field is not one of the Offer's current open questions (story 3.8)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the Offer's number, never the field's text."""
        super().__init__(f"this field is not an open question of Offer #{display_no}")


class JobError(Exception):
    """Base error for the generation jobs (story 3.7)."""


class JobNotFound(JobError):  # noqa: N818 - named like OfferNotFound
    """No generation job has this id."""

    def __init__(self) -> None:
        """Build the error; the message names no id."""
        super().__init__("no generation job has this id")


class MailboxError(Exception):
    """Base error of the job-alert mailbox (story 2.3).

    Messages name what failed, never the address, the password or a message's content.
    """


class MailboxUnavailable(MailboxError):  # noqa: N818 - name fixed by the spec
    """The mailbox could not be reached: a connection, TLS, timeout or protocol failure."""


class MailboxAuthFailed(MailboxError):  # noqa: N818 - name fixed by the spec
    """The mailbox refused the login: the address or the app password is wrong or revoked."""


class MailboxConfigRejected(MailboxError):  # noqa: N818 - named like its siblings
    """The mailbox refused the configured folder, a search or a fetch (a NO or BAD reply)."""


class WatcherBusy(Exception):  # noqa: N818 - named like the other refusals
    """A Watcher run is already in progress; a manual run does not queue behind it."""


class WatcherSinceInvalid(Exception):  # noqa: N818 - named like the other refusals
    """A manual run named a first day in the future or beyond the look-back limit."""


class ResolutionsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a resolution attempt or candidate (story 8.3b)."""


class PostingReadsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a posting read (story 8.4a)."""


class PostingMatchDecisionsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a match decision (story 8.4b)."""


class CareersHealthAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a careers health observation (story 8.5)."""


class EnsembleRunsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a stored Ensemble run, fallback or override.

    A run is story 4.3's; a fallback is a baseline adaptation kept because the Ensemble gave no
    CV (story 4.3b); an override is Bruno's choice of a candidate over the Judge's pick (4.5).
    """


class EmployerRegistryAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change or delete a board probe or a declaration (story 8.6a)."""


class HiddenOffersAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change, delete or repeat an Offer's hidden marker (QF-1)."""


class ObservedFormsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change, delete or repeat an observed field list (story 6.4)."""


class PrefillsAppendOnlyViolation(StoreError):  # noqa: N818 - named like its siblings
    """The database refused to change, delete or repeat a pre-fill outcome (story 6.5)."""


class FormNotReadable(Exception):  # noqa: N818 - named like the other refusals
    """The Offer's form cannot be read: no apply URL, a job board, or off the allowlist (6.4).

    Attributes:
        reason: The closed reason: ``no_apply_url``, ``job_board`` or ``not_allowlisted``.
        board: The job board's domain, with ``job_board`` only.
    """

    def __init__(self, display_no: int, reason: str, board: str | None = None) -> None:
        """Build the error; the message names the reason, never the URL."""
        super().__init__(f"the form of Offer #{display_no} cannot be read: {reason}")
        self.reason = reason
        self.board = board


class FormNotRead(Exception):  # noqa: N818 - named like the other refusals
    """The Offer's field list was not read from its form: a pre-fill needs it (story 6.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the remedy: read the form first."""
        super().__init__(
            f"the form of Offer #{display_no} was not read: press Lire le formulaire first"
        )


class FormChanged(Exception):  # noqa: N818 - named like the other refusals
    """The frozen list no longer matches a stored read of the Offer's form (story 6.5).

    The form was re-read between the freeze and the fill, or the apply URL changed; nothing was
    typed, and pressing again freezes or reuses against the current read.
    """

    def __init__(self, display_no: int) -> None:
        """Build the error; the message tells Bruno to press again."""
        super().__init__(
            f"the form of Offer #{display_no} changed since its package was frozen: press again"
        )


class AlreadySubmitted(Exception):  # noqa: N818 - named like the other refusals
    """The Application was marked submitted, or has moved past it: no pre-fill (story 6.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says why nothing is filled."""
        super().__init__(
            f"Offer #{display_no}'s application is already marked submitted: nothing is filled"
        )


class CheckEmployerSite(Exception):  # noqa: N818 - named like the other refusals
    """The latest pre-fill ended ``page_acted`` and Bruno has not said he checked (story 6.6)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the check to make first."""
        super().__init__(
            f"the last pre-fill of Offer #{display_no} saw the page act on its own: check the "
            "employer's site, then say so, before filling again"
        )


class PrefillInProgress(Exception):  # noqa: N818 - named like the other refusals
    """A pre-fill of the same Application is running: the second press waits (story 6.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says to wait for the first pre-fill."""
        super().__init__(
            f"a pre-fill of Offer #{display_no} is already running: wait for it to finish"
        )


class OverrideRefused(Exception):  # noqa: N818 - named like the other refusals
    """Bruno's choice of a candidate over the Judge's pick was refused; nothing was written."""


class OverrideStale(OverrideRefused):
    """The run he chose in is not the Offer's latest, or its inputs changed (story 4.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says to read the run again."""
        super().__init__(
            f"the Ensemble run shown for Offer #{display_no} is no longer its latest: "
            "read the run again"
        )


class OverrideInputsChanged(OverrideRefused):
    """The Offer, its Score or the CV changed since the run he chose in (story 4.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the remedy: a new run."""
        super().__init__(
            f"the Offer, its Score or the CV changed since this Ensemble run of Offer "
            f"#{display_no}: re-run the Ensemble (`uv run python -m companion offer ensemble "
            f"{display_no}`)"
        )


class ApplicationSubmitted(OverrideRefused):
    """The Offer's Application is already marked submitted, or later (story 4.5)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says why the package can no longer change."""
        super().__init__(
            f"the Application of Offer #{display_no} is already marked submitted: the CV sent "
            "can no longer be changed"
        )


class NotSelectable(OverrideRefused):
    """The adapter he chose is not a kept candidate of the run (story 4.5)."""

    def __init__(self, adapter: str) -> None:
        """Build the error; the message names the adapter only."""
        super().__init__(
            f"the {adapter} candidate was not kept in this run: only a kept candidate can be chosen"
        )


class PostingMatchRefused(Exception):  # noqa: N818 - named like the other refusals
    """A confirmation or a rejection of a found posting was refused; nothing was written."""


class PostingMatchChanged(PostingMatchRefused):
    """The read Bruno saw is no longer the Offer's proposal (story 8.4b)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says to read the Offer again."""
        super().__init__(
            f"the posting found for Offer #{display_no} has changed since it was shown: "
            "read the Offer again"
        )


class OfferAlreadyHydrated(PostingMatchRefused):
    """The Offer is no longer ``snippet_only``: its text was pasted or confirmed meanwhile."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message names the Offer."""
        super().__init__(f"Offer #{display_no} already holds its full text: read it again")


class MatchKeptSubmitted(PostingMatchRefused):
    """The Offer's Application is marked submitted: its confirmed posting stays (story 9.3)."""

    def __init__(self, display_no: int) -> None:
        """Build the error; the message says why the posting is kept."""
        super().__init__(
            f"Offer #{display_no}'s application is already marked submitted: its posting is kept"
        )


class PostingUrlRefused(Exception):  # noqa: N818 - named like the other refusals
    """A pasted apply URL alone could not hydrate its Offer (story 8.4c); nothing was written."""


class ApplyUrlNotReadable(PostingUrlRefused):
    """The pasted apply URL is on no host ProPulse may read: paste the text too."""

    def __init__(self, host: str) -> None:
        """Build the error; the message names the host."""
        super().__init__(f"ProPulse can't read {host}: paste the posting text too.")


class ApplyUrlUndeclared(ApplyUrlNotReadable):
    """The pasted apply URL is on a host no registry entry declares, and could be (story 8.6b).

    Nothing was sent to it: ProPulse proposes an entry derived from the URL, read once Bruno
    declares it.
    """

    def __init__(self, host: str) -> None:
        """Build the error; the message names the host."""
        PostingUrlRefused.__init__(
            self, f"{host} is not declared: declare it to read this posting, or paste its text."
        )


class PostingUnreadable(PostingUrlRefused):
    """The pasted apply URL's posting was read and did not come back ``ok``."""

    def __init__(self, host: str) -> None:
        """Build the error; the message names the host."""
        super().__init__(f"Couldn't read the posting at {host}: paste its text.")


class EmployerProposalRefused(Exception):  # noqa: N818 - named like the other refusals
    """A decision on a registry proposal or an accepted entry was refused; nothing was written."""


class ProposalNotPending(EmployerProposalRefused):
    """The proposal is unknown, already decided, or its company is declared now (story 8.6a)."""

    def __init__(self) -> None:
        """Build the error; the message says to read the proposals again."""
        super().__init__("this proposal is no longer pending: read the proposals again")


class EmployerAlreadyDeclared(EmployerProposalRefused):
    """The entry's name or an alias is already declared, in the file or in the app."""

    def __init__(self, name: str) -> None:
        """Build the error, naming the entry."""
        super().__init__(f"{name} is already declared: nothing was added")


class EntryRefusedJobBoard(EmployerProposalRefused):
    """The entry points at LinkedIn or another job board, which ProPulse never reads."""

    def __init__(self, board: str) -> None:
        """Build the error, naming the job board."""
        super().__init__(f"{board} is a job board ProPulse never reads: nothing was added")


class EntryNotActive(EmployerProposalRefused):
    """The entry to revoke is unknown or already revoked."""

    def __init__(self) -> None:
        """Build the error; the message says to read the proposals again."""
        super().__init__("this entry is not declared in the app: read the proposals again")


class UrlNotProposable(EmployerProposalRefused):
    """A pasted apply URL proposes no entry (story 8.6b); nothing was written or sent."""

    def __init__(self, message: str) -> None:
        """Build the error from the reason, named for Bruno."""
        super().__init__(message)


class OfferNotInEvidence(EmployerProposalRefused):
    """The proposal matched no posting for this Offer: it cannot be decided from its Brief."""

    def __init__(self, display_no: int) -> None:
        """Build the error, naming the Offer."""
        super().__init__(f"this proposal matched no posting for Offer #{display_no}")
