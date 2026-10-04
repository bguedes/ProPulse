"""The Ensemble's vocabulary: its adapters, its candidates and one run's outcome (AD-12, AD-19).

Three adapters write a candidate CV each, concurrently (story 4.1): ``ats`` optimises for the
applicant tracking system, ``recruiter`` for the human reader, and ``balanced`` for both at
once. Each adapter answers through its own :class:`~propulse.domain.llm.LlmRole`, so its model
is configuration (AD-3). A node that times out or raises is dropped, and the others' candidates
are kept: an :class:`EnsembleRun` holds both. The node itself is never run again; its gateway
call retries as its ``models.toml`` row allows, within the role's call budget.

Every candidate is gated before the Judge sees it (story 4.2, AD-11, ADR-0007). A candidate
that fails the claim gate (a fabrication or a dropped required claim), the language gate or the
tone gate is discarded entirely, never penalised, and named with the gates that rejected it and
their rule codes (:func:`gate_failures`), never a word of its text; a gate that timed out or
raised discards its candidate too. A missing keyword only flags a survivor: the Judge scores
keyword recall (story 4.3). The run is ``ok`` with two survivors or more, ``degraded`` with one
and ``no_survivor`` with none, its :attr:`EnsembleRun.reason` naming why.

A Judge then scores the survivors (story 4.3): keyword recall, narrative coherence and tone
alignment are its judgment (:class:`JudgeScoreline`, integers 0 to 100, with a one-line
verdict), and it picks the winner among the survivors (:class:`JudgeDecision`). Section-header
regularity is computed here, deterministically (:func:`section_header_regularity`), and factual
preservation is never scored: the claim gate enforced it on every survivor. A Judge that times
out, raises, or names a winner that is not a survivor leaves the run ``judge_unavailable``,
its survivors kept and no winner.

These models are the only definition of a candidate and of a Judge decision (AD-19): the
Ensemble produces them, and the store and the deliberation surface of story 4.4 consume them.
"""

import re
from collections.abc import Collection, Sequence
from enum import StrEnum, unique
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from propulse.domain.adaptation import GatedAttempt
from propulse.domain.claim_diff import ClaimDiff
from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import stage_run_key
from propulse.domain.tone import ToneRule, ToneVerdict

STAGE_PREFIX: Final = "ensemble:"
TIMEOUT_REASON: Final = "timeout"
"""The reason a node is dropped when it exceeded its timeout; any other names an error type."""
NODE_TIMEOUT_MARGIN_S: Final = 30.0
"""What a node's timeout adds to its role's call budget, in seconds. The gateway's own deadline
ends the call first; the node timeout is only a safety net."""
MAX_REASON_LENGTH: Final = 100
GATE_STAGE_SUFFIX: Final = ":gate"
"""A gate's stage is its adapter's, plus this suffix: ``ensemble:ats:gate``."""
GATE_SUFFIX: Final = "_gate"
"""A gate node is named after its adapter, plus this suffix: ``ats_gate``."""
NORMAL_SURVIVORS: Final = 2
"""How many survivors make a run ``ok``; one makes it ``degraded``."""
RUN_STAGE: Final = "ensemble"
"""The stage a whole run's key is derived from."""
JUDGE_STAGE: Final = f"{STAGE_PREFIX}judge"
"""The stage the Judge's call is recorded under: ``ensemble:judge``."""
SCORE_MIN: Final = 0
SCORE_MAX: Final = 100
MAX_VERDICT_LENGTH: Final = 160
"""The longest verdict the Judge may write for one candidate, in characters."""
MAX_RATIONALE_LENGTH: Final = 300
"""The longest one-line rationale the Judge may give for its pick, in characters."""
FACTUAL_ENFORCED: Final = "enforced"
"""Factual preservation, as shown for every survivor: the claim gate enforced it."""
type FactualPreservation = Literal["enforced"]


@unique
class EnsembleAdapter(StrEnum):
    """The three adapters, in the fixed order they are shown and run."""

    ATS = "ats"
    RECRUITER = "recruiter"
    BALANCED = "balanced"

    @property
    def role(self) -> LlmRole:
        """The role whose ``models.toml`` row answers this adapter."""
        return ADAPTER_ROLES[self]

    @property
    def stage(self) -> str:
        """The stage name its run key is derived from: ``ensemble:<adapter>``."""
        return f"{STAGE_PREFIX}{self.value}"

    @property
    def gate_stage(self) -> str:
        """The stage its gate's run key is derived from: ``ensemble:<adapter>:gate``."""
        return f"{self.stage}{GATE_STAGE_SUFFIX}"


ADAPTER_ROLES: Final[dict[EnsembleAdapter, LlmRole]] = {
    EnsembleAdapter.ATS: LlmRole.ENSEMBLE_ATS,
    EnsembleAdapter.RECRUITER: LlmRole.ENSEMBLE_RECRUITER,
    EnsembleAdapter.BALANCED: LlmRole.ENSEMBLE_BALANCED,
}


def ensemble_run_key(
    adapter: EnsembleAdapter, offer_id: UUID, input_hash: str, config_version: str
) -> str:
    """``short_hash(ensemble:<adapter> | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(adapter.stage, offer_id, input_hash, config_version)


def ensemble_gate_run_key(
    adapter: EnsembleAdapter, offer_id: UUID, input_hash: str, config_version: str
) -> str:
    """``short_hash(ensemble:<adapter>:gate | offer_id | input_hash | config_version)``.

    The gate's extractor call is recorded under its own key, so the cost ledger tells a
    candidate's generation apart from its gate.
    """
    return stage_run_key(adapter.gate_stage, offer_id, input_hash, config_version)


def ensemble_run_key_of(offer_id: UUID, input_hash: str, config_version: str) -> str:
    """A whole run's key: ``short_hash(ensemble | offer_id | input_hash | config_version)``."""
    return stage_run_key(RUN_STAGE, offer_id, input_hash, config_version)


def judge_run_key(offer_id: UUID, input_hash: str, config_version: str) -> str:
    """``short_hash(ensemble:judge | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(JUDGE_STAGE, offer_id, input_hash, config_version)


def section_headings(cv: CvDocument) -> tuple[str, ...]:
    """The CV's non-empty sections, each with its item count: never a word of its text.

    Returns:
        For example ``("header", "summary (3)", "experience (5)", "languages (2)")``, in the
        document's order.
    """
    headings: list[str] = []
    for name in CvDocument.model_fields:
        value = getattr(cv, name)
        if isinstance(value, tuple):
            if value:
                headings.append(f"{name} ({len(value)})")
        else:
            headings.append(name)
    return tuple(headings)


EXPECTED_SECTIONS: Final = ("summary", "experience", "education", "languages")
"""The sections every adapted CV is expected to fill, in canonical order, after its header."""
MIN_DATED_ENTRIES: Final = 2
"""How many dated experience entries it takes to show an order."""
_YEAR: Final = re.compile(r"\b(?:19|20)\d{2}\b")


def _start_year(entry: ExperienceEntry) -> int | None:
    """The first year its period names, or ``None`` when it names none."""
    found = _YEAR.search(entry.period_text)
    return None if found is None else int(found.group())


def _most_recent_first(entries: tuple[ExperienceEntry, ...]) -> bool:
    """Whether at least two entries are dated and start in non-increasing years.

    Fewer than two dated entries leave nothing to check, so the order is not shown: it fails.
    """
    years = [year for year in map(_start_year, entries) if year is not None]
    if len(years) < MIN_DATED_ENTRIES:
        return False
    return all(earlier >= later for earlier, later in zip(years, years[1:], strict=False))


def _complete(entries: tuple[ExperienceEntry, ...]) -> bool:
    """Whether there is an entry, and every entry names its employer, role and period."""
    return bool(entries) and all(
        entry.employer.strip() and entry.role.strip() and entry.period_text.strip()
        for entry in entries
    )


def section_header_regularity(cv: CvDocument) -> int:
    """How regular the CV's structure is, 0 to 100: a pure function, the same every time.

    Seven checks, each worth the same: the header names someone; each of
    :data:`EXPECTED_SECTIONS` is non-empty; the experience entries are in canonical order, most
    recent first by the first year each period names (an undated entry is not counted, and
    fewer than two dated entries fail it: nothing shows the order); and every entry names its
    employer, its role and its period (no entry fails it). Certifications are optional, so
    never checked.

    Returns:
        ``round(100 × passed / 7)``.
    """
    checks = [bool(cv.header.name.strip())]
    checks += [bool(getattr(cv, name)) for name in EXPECTED_SECTIONS]
    checks.append(_most_recent_first(cv.experience))
    checks.append(_complete(cv.experience))
    return round(SCORE_MAX * sum(checks) / len(checks))


class CvCandidate(BaseModel):
    """One adapter's candidate CV, as written, before its gate.

    Attributes:
        adapter: The adapter that wrote it.
        role: That adapter's role.
        cv: The candidate CV, its header put back verbatim.
        duration_ms: How long its node ran, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    cv: CvDocument
    duration_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _role_matches(self) -> Self:
        if self.role is not self.adapter.role:
            raise ValueError(f"the {self.adapter.value} adapter answers as {self.adapter.role}")
        return self


class DroppedNode(BaseModel):
    """An adapter whose node produced no candidate.

    Attributes:
        adapter: The adapter.
        reason: ``timeout``, or the type of the error its node raised; never a message. A
            longer reason is cut to :data:`MAX_REASON_LENGTH` characters, never refused, since
            it is built inside LangGraph's error handler.
        duration_ms: How long its node ran before it was dropped, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    reason: str = Field(min_length=1, max_length=MAX_REASON_LENGTH)
    duration_ms: int = Field(default=0, ge=0)

    @field_validator("reason", mode="before")
    @classmethod
    def _cut(cls, value: object) -> object:
        return value[:MAX_REASON_LENGTH] if isinstance(value, str) else value

    @property
    def role(self) -> LlmRole:
        """The adapter's role."""
        return self.adapter.role


@unique
class DiscardGate(StrEnum):
    """Why a candidate was discarded: a blocking gate it failed, or its gate's own failure."""

    CLAIMS = "claims"
    LANGUAGE = "language"
    TONE = "tone"
    TIMEOUT = "timeout"
    ERROR = "error"


@unique
class RunStatus(StrEnum):
    """A run's outcome: by its number of survivors, or ``judge_unavailable`` (story 4.3)."""

    OK = "ok"
    DEGRADED = "degraded"
    NO_SURVIVOR = "no_survivor"
    JUDGE_UNAVAILABLE = "judge_unavailable"


class GateFailure(BaseModel):
    """One reason a candidate was discarded.

    Attributes:
        gate: The gate it failed, or ``timeout`` or ``error`` when its gate could not run.
        codes: The rule codes: ``fabricated:<reason>:<item hash>`` and ``dropped:<claim
            fingerprint>`` for the claim gate, ``detected:<language>`` for the language gate,
            ``banned_phrase:<denylist term>``, ``sentence_length:<mean>`` and ``em_dash`` for
            the tone gate, the error's type for ``error``; never a word of the CV.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: DiscardGate
    codes: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """The gate, or ``error: <type>`` for a gate that raised."""
        if self.gate is DiscardGate.ERROR and self.codes:
            return f"error: {self.codes[0]}"
        return self.gate.value


def claim_codes(verdict: ClaimDiff) -> tuple[str, ...]:
    """Each fabrication's reason and item hash, then each dropped claim's fingerprint."""
    fabricated = tuple(
        f"fabricated:{finding.reason}:{short_hash(finding.text)}"
        for finding in verdict.fabrications
    )
    dropped = tuple(f"dropped:{claim.fingerprint}" for claim in verdict.drops)
    return (*fabricated, *dropped)


def tone_codes(verdict: ToneVerdict) -> tuple[str, ...]:
    """Each broken rule once, in the gate's order; a banned phrase names its denylist term.

    The em-dash rule's phrase is a bullet of the CV, so it is never named.
    """
    codes: list[str] = []
    for violation in verdict.violations:
        if violation.rule is ToneRule.EM_DASH:
            code = violation.rule.value
        else:
            code = f"{violation.rule.value}:{violation.phrase}"
        if code not in codes:
            codes.append(code)
    return tuple(codes)


def gate_failures(gated: GatedAttempt) -> tuple[GateFailure, ...]:
    """The blocking gates ``gated`` failed, claims, language then tone; empty when it survives.

    The keyword gate never discards a candidate: its misses are carried on the survivor.
    """
    failures: list[GateFailure] = []
    if not gated.verdict.passed:
        failures.append(GateFailure(gate=DiscardGate.CLAIMS, codes=claim_codes(gated.verdict)))
    if gated.detected is not None:
        detected = (f"detected:{gated.detected}",)
        failures.append(GateFailure(gate=DiscardGate.LANGUAGE, codes=detected))
    if not gated.tone.passed:
        failures.append(GateFailure(gate=DiscardGate.TONE, codes=tone_codes(gated.tone)))
    return tuple(failures)


class GatedCandidate(CvCandidate):
    """A candidate that passed every blocking gate: a survivor the Judge will see.

    Attributes:
        missing_keywords: The Offer's keywords absent from its opening sections: flagged, not
            discarded, since the Judge scores keyword recall.
        gate_duration_ms: How long its gate node ran, in milliseconds.
    """

    missing_keywords: tuple[str, ...] = ()
    gate_duration_ms: int = Field(default=0, ge=0)


class DiscardedCandidate(BaseModel):
    """A candidate its gate discarded entirely; it never reaches the Judge.

    Attributes:
        adapter: The adapter that wrote it.
        failures: Each blocking gate it failed with its rule codes, or its gate's own timeout
            or error; at least one.
        duration_ms: How long its adapter node ran, in milliseconds.
        gate_duration_ms: How long its gate node ran, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    failures: tuple[GateFailure, ...] = Field(min_length=1)
    duration_ms: int = Field(default=0, ge=0)
    gate_duration_ms: int = Field(default=0, ge=0)

    @property
    def role(self) -> LlmRole:
        """The adapter's role."""
        return self.adapter.role

    @property
    def gates(self) -> tuple[str, ...]:
        """The gates that discarded it, each once, in order."""
        return tuple(dict.fromkeys(failure.gate.value for failure in self.failures))


def _one_line(value: str) -> str:
    """``value`` stripped; refused when it is empty or spans several lines (any separator)."""
    if len(value.splitlines()) > 1:
        raise ValueError("must be one line")
    stripped = value.strip()
    if not stripped:
        raise ValueError("must say something")
    return stripped


class JudgeScoreline(BaseModel):
    """The Judge's scores of one survivor, and its one-line verdict: its judgment only.

    Factual preservation is never here: the claim gate enforced it before the Judge saw the
    candidate. Section-header regularity is never here either: it is computed
    (:func:`section_header_regularity`).

    Attributes:
        adapter: The survivor's adapter.
        keyword_recall: How well it carries the Offer's keywords, 0 to 100.
        narrative_coherence: How well it reads as one story, 0 to 100.
        tone_alignment: How well its tone fits the Offer, 0 to 100.
        verdict: Why, in one line of at most :data:`MAX_VERDICT_LENGTH` characters.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    keyword_recall: int = Field(ge=SCORE_MIN, le=SCORE_MAX)
    narrative_coherence: int = Field(ge=SCORE_MIN, le=SCORE_MAX)
    tone_alignment: int = Field(ge=SCORE_MIN, le=SCORE_MAX)
    verdict: str = Field(min_length=1, max_length=MAX_VERDICT_LENGTH)

    @field_validator("verdict")
    @classmethod
    def _verdict_one_line(cls, value: str) -> str:
        return _one_line(value)


class JudgeDecision(BaseModel):
    """The Judge's schema-constrained answer: a scoreline per survivor and its pick.

    The Judge picks, it never synthesises: its winner is one of the survivors, as written.

    Attributes:
        scorelines: One scoreline per survivor.
        winner: The survivor it picks.
        rationale: Why, in one line of at most :data:`MAX_RATIONALE_LENGTH` characters.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    scorelines: tuple[JudgeScoreline, ...] = Field(min_length=1, max_length=len(EnsembleAdapter))
    winner: EnsembleAdapter
    rationale: str = Field(min_length=1, max_length=MAX_RATIONALE_LENGTH)

    @field_validator("rationale")
    @classmethod
    def _rationale_one_line(cls, value: str) -> str:
        return _one_line(value)

    def scoreline(self, adapter: EnsembleAdapter) -> JudgeScoreline | None:
        """The adapter's scoreline, or ``None`` when the Judge gave none."""
        return next((line for line in self.scorelines if line.adapter is adapter), None)


def decision_problem(decision: JudgeDecision, survivors: Collection[EnsembleAdapter]) -> str | None:
    """Why ``decision`` cannot stand for these survivors, or ``None`` when it can.

    It stands when it scores each survivor exactly once and nothing else, and its winner is a
    survivor. The reason names adapters only.
    """
    if decision.winner not in survivors:
        return f"the Judge named {decision.winner.value}, not a survivor"
    scored = [line.adapter for line in decision.scorelines]
    if len(scored) != len(set(scored)) or set(scored) != set(survivors):
        named = ", ".join(adapter.value for adapter in scored)
        return f"the Judge scored {named}, not each survivor once"
    return None


def judge_order(adapters: Sequence[EnsembleAdapter], run_key: str) -> tuple[EnsembleAdapter, ...]:
    """``adapters`` rotated by an offset derived from ``run_key``: the order the Judge sees.

    The rotation spreads position bias across runs while staying the same for the same key.
    """
    if not adapters:
        return ()
    offset = int(short_hash(run_key), 16) % len(adapters)
    return (*adapters[offset:], *adapters[:offset])


class EnsembleRun(BaseModel):
    """One Ensemble run: the candidates written, then gated, the nodes dropped, and the Judge.

    Every adapter is a candidate or a dropped node, once; every candidate is a survivor or
    discarded, once. The Judge ran only with a survivor: its decision stands for exactly the
    survivors, or it failed with a reason; never both.

    Attributes:
        candidates: Every candidate written, before its gate, in adapter order.
        dropped: The dropped adapter nodes, in adapter order; no gate ran for them.
        survivors: The candidates that passed every blocking gate, in adapter order.
        discarded: The candidates a gate discarded, in adapter order.
        decision: The Judge's scores and pick; ``None`` without a survivor, or when it failed.
        judge_failure: Why the Judge gave no decision (``timeout``, an error's type, or an
            invalid pick); ``None`` otherwise.
        judge_duration_ms: How long the Judge node ran, in milliseconds.
        judge_order: The order the survivors were shown to the Judge; empty when it was not
            called.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[CvCandidate, ...] = ()
    dropped: tuple[DroppedNode, ...] = ()
    survivors: tuple[GatedCandidate, ...] = ()
    discarded: tuple[DiscardedCandidate, ...] = ()
    decision: JudgeDecision | None = None
    judge_failure: str | None = Field(default=None, min_length=1, max_length=MAX_REASON_LENGTH)
    judge_duration_ms: int = Field(default=0, ge=0)
    judge_order: tuple[EnsembleAdapter, ...] = ()

    @field_validator("judge_failure", mode="before")
    @classmethod
    def _cut_failure(cls, value: object) -> object:
        return value[:MAX_REASON_LENGTH] if isinstance(value, str) else value

    @model_validator(mode="after")
    def _each_adapter_once(self) -> Self:
        adapters = [item.adapter for item in self.candidates]
        adapters += [item.adapter for item in self.dropped]
        if len(adapters) != len(set(adapters)):
            raise ValueError("an adapter appears more than once in an Ensemble run")
        gated = [item.adapter for item in self.survivors]
        gated += [item.adapter for item in self.discarded]
        written = {item.adapter for item in self.candidates}
        if len(gated) != len(set(gated)) or set(gated) != written:
            raise ValueError("every candidate is gated once: a survivor or discarded")
        return self

    @model_validator(mode="after")
    def _judged_survivors_only(self) -> Self:
        if self.decision is not None and self.judge_failure is not None:
            raise ValueError("the Judge decided or failed, never both")
        if not self.survivors and (self.decision is not None or self.judge_failure is not None):
            raise ValueError("the Judge runs only with a survivor")
        if self.decision is not None:
            problem = decision_problem(self.decision, [item.adapter for item in self.survivors])
            if problem is not None:
                raise ValueError(problem)
        shown = self.judge_order
        if shown and sorted(shown) != sorted(item.adapter for item in self.survivors):
            raise ValueError("the Judge was shown exactly the survivors")
        return self

    @property
    def winner(self) -> EnsembleAdapter | None:
        """The Judge's pick, a survivor; ``None`` without a decision."""
        return None if self.decision is None else self.decision.winner

    @property
    def status(self) -> RunStatus:
        """The run's status, by its survivors and its Judge.

        ``no_survivor`` with none; ``judge_unavailable`` when the Judge failed; otherwise
        ``ok`` with two survivors or more and ``degraded`` with one.
        """
        if not self.survivors:
            return RunStatus.NO_SURVIVOR
        if self.judge_failure is not None:
            return RunStatus.JUDGE_UNAVAILABLE
        return RunStatus.OK if len(self.survivors) >= NORMAL_SURVIVORS else RunStatus.DEGRADED

    @property
    def reason(self) -> str | None:
        """Why the run is not ``ok``, in adapter order; ``None`` when ``ok``.

        For example ``recruiter discarded by tone; ats dropped: timeout``; when the Judge
        failed, ``judge unavailable: timeout`` comes first. Adapters, gates and reasons only.
        """
        if self.status is RunStatus.OK:
            return None
        judge = None if self.judge_failure is None else f"judge unavailable: {self.judge_failure}"
        if judge is not None and len(self.survivors) >= NORMAL_SURVIVORS:
            return judge
        discarded = {item.adapter: item for item in self.discarded}
        dropped = {item.adapter: item for item in self.dropped}
        parts: list[str] = []
        for adapter in EnsembleAdapter:
            if adapter in discarded:
                labels = dict.fromkeys(failure.label for failure in discarded[adapter].failures)
                parts.append(f"{adapter.value} discarded by {' and '.join(labels)}")
            elif adapter in dropped:
                parts.append(f"{adapter.value} dropped: {dropped[adapter].reason}")
        if judge is not None:
            parts.insert(0, judge)
        return "; ".join(parts) or "no adapter ran"
