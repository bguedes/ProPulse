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

These models are the only definition of a candidate (AD-19): the Ensemble produces them, and
the store and the Judge of stories 4.3 and 4.4 will consume them.
"""

from enum import StrEnum, unique
from typing import Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from propulse.domain.adaptation import GatedAttempt
from propulse.domain.claim_diff import ClaimDiff
from propulse.domain.cv import CvDocument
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
    """A run's outcome, by its number of survivors."""

    OK = "ok"
    DEGRADED = "degraded"
    NO_SURVIVOR = "no_survivor"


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


class EnsembleRun(BaseModel):
    """One Ensemble run: the candidates written, then gated, and the nodes dropped.

    Every adapter is a candidate or a dropped node, once; every candidate is a survivor or
    discarded, once.

    Attributes:
        candidates: Every candidate written, before its gate, in adapter order.
        dropped: The dropped adapter nodes, in adapter order; no gate ran for them.
        survivors: The candidates that passed every blocking gate, in adapter order.
        discarded: The candidates a gate discarded, in adapter order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[CvCandidate, ...] = ()
    dropped: tuple[DroppedNode, ...] = ()
    survivors: tuple[GatedCandidate, ...] = ()
    discarded: tuple[DiscardedCandidate, ...] = ()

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

    @property
    def status(self) -> RunStatus:
        """``ok`` with two survivors or more, ``degraded`` with one, ``no_survivor`` with none."""
        if len(self.survivors) >= NORMAL_SURVIVORS:
            return RunStatus.OK
        return RunStatus.DEGRADED if self.survivors else RunStatus.NO_SURVIVOR

    @property
    def reason(self) -> str | None:
        """Why the run is degraded or has no survivor, in adapter order; ``None`` when ``ok``.

        For example ``recruiter discarded by tone; ats dropped: timeout``: adapters, gates and
        reasons only.
        """
        if self.status is RunStatus.OK:
            return None
        discarded = {item.adapter: item for item in self.discarded}
        dropped = {item.adapter: item for item in self.dropped}
        parts: list[str] = []
        for adapter in EnsembleAdapter:
            if adapter in discarded:
                labels = dict.fromkeys(failure.label for failure in discarded[adapter].failures)
                parts.append(f"{adapter.value} discarded by {' and '.join(labels)}")
            elif adapter in dropped:
                parts.append(f"{adapter.value} dropped: {dropped[adapter].reason}")
        return "; ".join(parts) or "no adapter ran"
