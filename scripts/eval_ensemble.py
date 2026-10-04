"""Evaluate the Ensemble against the single-prompt baseline on a private corpus (story 4.7).

For each Offer of the corpus (``<host data dir>/eval/corpus/*.json``, at least 10, never
committed; see ``eval/README.md``), the harness runs, through the real composition (the gateway,
the models of ``models.toml``, the adaptation stage and the Ensemble):

1. **the baseline**: ``AdaptStage``'s attempts loop alone (the single well-engineered prompt,
   gated and retried with feedback as generation runs it);
2. **the Ensemble**: the three adapters, their gates and the Judge's pick. With no winner, the
   arm is the baseline's output, as generation would ship it (counted as a fallback);
3. **the scoring**: the same single-candidate ``JUDGE`` call on each arm's output (shown under
   the same label), plus the computed section-header regularity. An output that failed a
   blocking gate (claims or language) scores 0. An arm that failed for an infrastructure
   reason (a model down, an unexpected exception) is unscored, never 0, and an offer the Judge
   could not score on both arms is left out of the comparison, its latencies kept.

A known bias: the Judge that scores the Ensemble's winner picked it among three, so a positive
result is an upper bound (``scorer_is_judge`` in the results).

A refusal by the cost cap aborts the run: nothing is written. So does a run with fewer than 10
offers scored on both arms.

The CV and its claims' flags are read from the app's store, opened read-only; nothing is
written to it. Spend is metered against the month's ledger (read) and kept in memory, so the
cost cap still holds. The results (``eval/latest.json`` by default) hold aggregates, latencies,
hashes and model names only (:class:`propulse.domain.evaluation.EvalResults`): never an Offer,
a CV or a verdict.

Usage::

    uv run python scripts/eval_ensemble.py
    uv run python scripts/eval_ensemble.py --corpus D:/eval/corpus --out eval/latest.json

Exit codes: 0 written, 1 the run failed (no store, no CV, the cost cap, fewer than 10 offers
scored, an invalid routing), 2 the corpus is missing, unreadable, malformed, holds a duplicate
or fewer than 10 offers.
"""

import argparse
import contextlib
import io
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse import observability  # noqa: E402
from propulse.config.evaluation import tracked_hashes  # noqa: E402
from propulse.config.models import ModelConfig, ModelRow, chain_version  # noqa: E402
from propulse.domain.adaptation import AdaptInputs, GatedAttempt  # noqa: E402
from propulse.domain.claims import required_fingerprints  # noqa: E402
from propulse.domain.components import Component  # noqa: E402
from propulse.domain.cost import CostEntry, RoleSpend  # noqa: E402
from propulse.domain.cv import CvDocument  # noqa: E402
from propulse.domain.ensemble import (  # noqa: E402
    ADAPTER_ROLES,
    EnsembleAdapter,
    EnsembleRun,
    JudgeDecision,
    JudgeScoreline,
    decision_problem,
)
from propulse.domain.evaluation import (  # noqa: E402
    LINUX,
    MACOS,
    MIN_CORPUS_SIZE,
    WINDOWS,
    ZERO,
    CriterionScores,
    EvalResults,
    NothingScoredError,
    OfferOutcome,
    Platform,
    check_identity,
    criterion_scores,
    summarise,
)
from propulse.domain.hashing import short_hash  # noqa: E402
from propulse.domain.inputs import InputVersion  # noqa: E402
from propulse.domain.llm import ChatMessage, LlmRole  # noqa: E402
from propulse.domain.offers import MANUAL_SOURCE, Offer, TargetLanguage, fingerprint  # noqa: E402
from propulse.observability.envelope import AuditEntry  # noqa: E402
from propulse.ports.cost import CostLedger  # noqa: E402
from propulse.ports.errors import CostCapExceeded, LlmError  # noqa: E402
from propulse.ports.llm import LLMGateway  # noqa: E402

if TYPE_CHECKING:
    from propulse.adapters.store import StoreSessions
    from propulse.config.settings import Settings

DEFAULT_OUT: Final = ROOT / "eval" / "latest.json"
CORPUS_SUBDIR: Final = Path("eval") / "corpus"
CORPUS_GLOB: Final = "*.json"
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CORPUS: Final = 2
SCORED_AS: Final = EnsembleAdapter.BALANCED
"""The label both arms' outputs are shown to the Judge under, so neither gets a different one."""
ARM_BASELINE: Final = "baseline"
SCORE_BASELINE: Final = "baseline:judge"
SCORE_ENSEMBLE: Final = "ensemble:judge"
OFFER_NAMESPACE: Final = UUID("5f0e7a52-4c1b-4d0e-9a57-0e4a1f7c4e47")
"""Derives each corpus Offer's id from its hash, so its run keys stay the same across runs."""
SEEN_AT: Final = "2026-01-01T00:00:00Z"
CONTAINER_HOST: Final = "host.docker.internal"
HOST_SIDE: Final = "localhost"
MS_PER_S: Final = 1000
EVALUATED_ROLES: Final = (
    LlmRole.CV_ADAPTER,
    LlmRole.CLAIM_EXTRACTOR,
    *ADAPTER_ROLES.values(),
    LlmRole.JUDGE,
)
SLOW_PATH_KEY: Final = "slow_path"
FALLBACK_USED_KEY: Final = "fallback_used"
COST_CAP_ERROR: Final = CostCapExceeded.__name__
"""How the Ensemble records a node or Judge refused by the cost cap: the error's type name."""


class CostCapAbort(Exception):  # noqa: N818 - an abort, named for what it is
    """The cost cap refused a call: the run stops, nothing is written."""


class CorpusError(Exception):
    """The corpus is missing, malformed or too small; the message names files, never text."""


class CorpusOffer(BaseModel):
    """One corpus file: a real posting and the language its application is written in.

    Attributes:
        title: The job title.
        company: The hiring company.
        description: The full posting text.
        target_language: ``en`` or ``fr``.
        keywords: The posting's keywords the CV holds, which the adapted CV should surface
            first (optional: the app takes them from the Scorer's ``matched``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1)
    company: str = Field(min_length=1)
    description: str = Field(min_length=1)
    target_language: TargetLanguage
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CorpusEntry:
    """A corpus Offer and its anonymous id: the short hash of its file's content."""

    offer_id: str
    offer: CorpusOffer


def load_corpus(directory: Path) -> tuple[CorpusEntry, ...]:
    """Read every ``*.json`` file of ``directory``, in name order.

    Raises:
        CorpusError: The directory is missing, an entry cannot be read, a file is not a valid
            corpus Offer or duplicates another, or fewer than :data:`MIN_CORPUS_SIZE` offers
            are there.
    """
    if not directory.is_dir():
        raise CorpusError(f"no corpus directory at {directory}: see eval/README.md")
    entries: list[CorpusEntry] = []
    seen: dict[str, str] = {}
    for path in sorted(directory.glob(CORPUS_GLOB)):
        try:
            raw = path.read_bytes()
        except OSError as err:  # a directory, a permission refused
            raise CorpusError(f"{path.name} could not be read ({type(err).__name__})") from None
        try:
            offer = CorpusOffer.model_validate_json(raw)
        except ValidationError as err:  # its text may echo the posting: named by field only
            fields = sorted({".".join(str(part) for part in item["loc"]) for item in err.errors()})
            raise CorpusError(
                f"{path.name} is not a corpus offer (check {', '.join(fields) or 'its JSON'})"
            ) from None
        offer_id = short_hash(raw.replace(b"\r\n", b"\n"))
        if offer_id in seen:
            raise CorpusError(f"{path.name} duplicates {seen[offer_id]}: remove one of them")
        seen[offer_id] = path.name
        entries.append(CorpusEntry(offer_id, offer))
    if len(entries) < MIN_CORPUS_SIZE:
        raise CorpusError(
            f"the corpus at {directory} holds {len(entries)} offers: at least "
            f"{MIN_CORPUS_SIZE} offers are needed"
        )
    return tuple(entries)


def corpus_offer(entry: CorpusEntry, number: int) -> Offer:
    """The corpus Offer as an app Offer: pasted, never stored, its id derived from its hash."""
    item = entry.offer
    return Offer(
        id=uuid5(OFFER_NAMESPACE, entry.offer_id),
        display_no=number,
        source=MANUAL_SOURCE,
        native_id=f"eval:{entry.offer_id}",
        title=item.title,
        company=item.company,
        listing_url=f"eval:{entry.offer_id}",
        snippet="",
        fingerprint=fingerprint(item.company, item.title, None),
        hydration="pasted",
        description=item.description,
        first_seen_at=SEEN_AT,
    )


class BaselineStage(Protocol):
    """The adaptation stage's seams the harness uses: ``AdaptStage`` in production."""

    def gated_attempt(self, offer: Offer, inputs: AdaptInputs, this_run: str) -> GatedAttempt:
        """The baseline's attempts loop, nothing stored."""
        ...

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole,
        budget_s: float | None,
    ) -> CvDocument:
        """One adapter call."""
        ...

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        """The AD-11 gates on one candidate."""
        ...

    def extractor_messages(self, inputs: AdaptInputs, candidate: CvDocument) -> list[ChatMessage]:
        """The extractor's messages for one candidate."""
        ...


class CorpusSource:
    """The Ensemble's ``CandidateSource``: the corpus Offer's inputs, the stage's call and gate.

    ``inputs_of`` answers the inputs the harness registered for the Offer, built from the
    corpus file and the stored CV; it never reads a Score, since a corpus Offer has none.
    """

    def __init__(self, stage: BaselineStage) -> None:
        """Delegate every call and gate to ``stage``."""
        self._stage = stage
        self._inputs: dict[UUID, AdaptInputs] = {}

    def register(self, inputs: AdaptInputs) -> None:
        """Answer ``inputs`` for their Offer from now on."""
        self._inputs[inputs.offer_id] = inputs

    def inputs_of(self, offer: Offer) -> AdaptInputs:
        """The registered inputs of ``offer``."""
        return self._inputs[offer.id]

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole,
        budget_s: float | None,
    ) -> CvDocument:
        """One adapter call, exactly as the stage makes it."""
        return self._stage.generate_candidate(
            inputs, messages, this_run, role=role, budget_s=budget_s
        )

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        """The stage's gate."""
        return self._stage.gate(inputs, candidate, this_run, budget_s=budget_s)

    def extractor_messages(self, inputs: AdaptInputs, candidate: CvDocument) -> list[ChatMessage]:
        """The stage's extractor messages."""
        return self._stage.extractor_messages(inputs, candidate)


class RunsEnsemble(Protocol):
    """What the harness needs of the Ensemble: one unstored run."""

    def run(self, offer: Offer) -> EnsembleRun:
        """Run the three adapters and the Judge on ``offer``."""
        ...


class Judge(Protocol):
    """Scores one CV for one Offer's inputs; ``None`` when the Judge could not."""

    def __call__(self, inputs: AdaptInputs, cv: CvDocument, run_key: str) -> JudgeScoreline | None:
        """The Judge's scoreline of ``cv``."""
        ...


@dataclass(frozen=True)
class Rig:
    """The composed pieces one evaluation runs on.

    Attributes:
        stage: The baseline: ``AdaptStage``.
        source: The Ensemble's source over ``stage``, fed each Offer's inputs.
        ensemble: The Ensemble, wired with ``source`` and no repository.
        judge: The single-candidate Judge call.
        cv: The imported CV's current version.
        required_claims: Its claims Bruno marked required.
        clock: A monotonic clock, in seconds.
    """

    stage: BaselineStage
    source: CorpusSource
    ensemble: RunsEnsemble
    judge: Judge
    cv: InputVersion
    required_claims: frozenset[str]
    clock: Callable[[], float] = time.monotonic


def gateway_judge(gateway: LLMGateway, budget_s: float) -> Judge:
    """The Judge as the Ensemble calls it, on one candidate: its prompt, template and schema.

    A failed call or a decision that does not score exactly that one candidate answers
    ``None``; a refusal by the cost cap raises :class:`CostCapAbort`.
    """
    from propulse.ensemble.prompt_files import load_judge_prompt
    from propulse.ensemble.prompting import build_judge_template, judge_messages

    template = build_judge_template(load_judge_prompt())

    def judge(inputs: AdaptInputs, cv: CvDocument, run_key: str) -> JudgeScoreline | None:
        messages = judge_messages(template, inputs, {SCORED_AS: cv})
        try:
            decision = gateway.complete(
                LlmRole.JUDGE, messages, JudgeDecision, budget_s, run_key=run_key
            )
        except CostCapExceeded as err:
            raise CostCapAbort(str(err)) from err
        except LlmError:  # unscored, never guessed
            return None
        if decision_problem(decision, (SCORED_AS,)) is not None:
            return None
        return decision.scoreline(SCORED_AS)

    return judge


def eval_run_key(arm: str, offer_id: str, input_hash: str) -> str:
    """The run key an arm's calls on one Offer are recorded under."""
    return short_hash(f"eval|{arm}|{offer_id}|{input_hash}")


def _scores(rig: Rig, inputs: AdaptInputs, cv: CvDocument, run_key: str) -> CriterionScores | None:
    line = rig.judge(inputs, cv, run_key)
    return None if line is None else criterion_scores(line, cv, usable=True)


def _elapsed_ms(rig: Rig, started: float) -> int:
    return max(0, round((rig.clock() - started) * MS_PER_S))


def _winner_cv(run: EnsembleRun) -> CvDocument | None:
    """The winner's CV; ``None`` without a winner.

    Raises:
        ValueError: The winner is not among the survivors.
    """
    if run.winner is None:
        return None
    for item in run.survivors:
        if item.adapter is run.winner:
            return item.cv
    raise ValueError(f"the winner {run.winner.value} is not among the survivors")


def _cost_capped(run: EnsembleRun) -> bool:
    """Whether the cost cap refused a node, a gate or the Judge in ``run``."""
    reasons = [item.reason for item in run.dropped]
    reasons += [code for item in run.discarded for gate in item.failures for code in gate.codes]
    reasons.append(run.judge_failure or "")
    return any(COST_CAP_ERROR in reason for reason in reasons)


@dataclass(frozen=True, slots=True)
class _Baseline:
    """The baseline's attempt; ``None`` after a model failure or an error."""

    gated: GatedAttempt | None
    error: bool
    duration_ms: int


def _run_baseline(rig: Rig, offer: Offer, inputs: AdaptInputs, run_key: str) -> _Baseline:
    """The baseline's attempts loop, timed.

    Raises:
        CostCapAbort: The cost cap refused a call.
    """
    started = rig.clock()
    error = False
    gated: GatedAttempt | None = None
    try:
        gated = rig.stage.gated_attempt(offer, inputs, run_key)
    except CostCapExceeded as err:
        raise CostCapAbort(str(err)) from err
    except LlmError:  # a model failure: the arm is unscored, never 0
        pass
    except Exception:  # noqa: BLE001 - counted per offer, the run goes on
        error = True
    return _Baseline(gated, error, _elapsed_ms(rig, started))


def run_offer(
    rig: Rig, entry: CorpusEntry, number: int, *, say: Callable[[str], None] | None = None
) -> OfferOutcome:
    """Both arms on one corpus Offer, each scored by the Judge.

    Raises:
        CostCapAbort: The cost cap refused a call.
    """
    report = _say if say is None else say
    offer = corpus_offer(entry, number)
    inputs = AdaptInputs.of(
        offer,
        target_language=entry.offer.target_language,
        cv=rig.cv,
        required_claims=rig.required_claims,
        keywords=entry.offer.keywords,
    )
    rig.source.register(inputs)
    digest = inputs.input_hash()
    base = _run_baseline(rig, offer, inputs, eval_run_key(ARM_BASELINE, entry.offer_id, digest))

    started = rig.clock()
    ensemble_error = False
    try:
        run = rig.ensemble.run(offer)
        if _cost_capped(run):
            raise CostCapAbort(f"the cost cap refused a call of the Ensemble on offer {number}")
        winner = _winner_cv(run)
    except CostCapAbort:
        raise
    except Exception as err:  # noqa: BLE001 - counted as an error, the baseline ships
        ensemble_error, winner = True, None
        report(
            f"  offer {number} {entry.offer_id}: the Ensemble raised {type(err).__name__}; "
            "counted as an error, the baseline ships"
        )
    ensemble_ms = base.duration_ms + _elapsed_ms(rig, started)

    baseline: CriterionScores | None
    if base.gated is None:  # an infrastructure failure: unscored
        baseline = None
    elif not base.gated.usable:  # a blocking gate failed: the output scores 0
        baseline = ZERO
    else:
        key = eval_run_key(SCORE_BASELINE, entry.offer_id, digest)
        baseline = _scores(rig, inputs, base.gated.output, key)
    ensemble = (
        baseline
        if winner is None
        else _scores(rig, inputs, winner, eval_run_key(SCORE_ENSEMBLE, entry.offer_id, digest))
    )
    return OfferOutcome(
        offer_id=entry.offer_id,
        baseline=baseline,
        ensemble=ensemble,
        baseline_ms=base.duration_ms,
        ensemble_ms=ensemble_ms,
        ensemble_fallback=winner is None and not ensemble_error,
        ensemble_error=ensemble_error,
        baseline_error=base.error,
    )


class GatewayCounter:
    """An audit sink that keeps nothing but two counts of gateway calls.

    ``slow_path``: calls tagged ``slow_path`` (over 60 s); ``fallback_used``: calls answered by
    a fallback row.
    """

    def __init__(self) -> None:
        """Start at zero."""
        self.slow_path = 0
        self.fallback_used = 0

    def record(self, entry: AuditEntry) -> None:
        """Count ``entry`` when it is a gateway call tagged ``slow_path`` or ``fallback_used``."""
        if entry.component is not Component.GATEWAY:
            return
        payload = entry.payload or {}
        if payload.get(SLOW_PATH_KEY) is True:
            self.slow_path += 1
        if payload.get(FALLBACK_USED_KEY) is True:
            self.fallback_used += 1


def evaluate(
    rig: Rig,
    corpus: Sequence[CorpusEntry],
    *,
    platform: Platform,
    models: dict[str, str],
    config_hashes: dict[str, str],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    on_offer: Callable[[int, OfferOutcome], None] | None = None,
    say: Callable[[str], None] | None = None,
) -> EvalResults:
    """Run both arms over ``corpus`` and summarise them; the audit goes nowhere but a counter.

    The model names and the hashes are checked against the results file's patterns before any
    model call.

    Raises:
        ValidationError: A model name or a hash would not fit the results file (before any
            call), or fewer than 10 offers were scored on both arms.
        NothingScoredError: The Judge scored no offer on both arms.
        CostCapAbort: The cost cap refused a call.
    """
    check_identity(models, config_hashes)
    counter = GatewayCounter()
    observability.configure(counter)
    try:
        outcomes: list[OfferOutcome] = []
        for number, entry in enumerate(corpus, start=1):
            outcome = run_offer(rig, entry, number, say=say)
            outcomes.append(outcome)
            if on_offer is not None:
                on_offer(number, outcome)
    finally:
        observability.configure(None)
    return summarise(
        outcomes,
        recorded_at=now(),
        platform=platform,
        models=models,
        config_hashes=config_hashes,
        slow_path_count=counter.slow_path,
        fallback_used_count=counter.fallback_used,
        cv_version=rig.cv.version,
    )


def write_results(results: EvalResults, path: Path) -> None:
    """Write ``results`` as indented JSON with LF line endings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(results.model_dump(mode="json"), indent=2, sort_keys=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def platform_of(name: str = sys.platform) -> Platform:
    """``macos``, ``windows`` or ``linux``, from ``sys.platform``."""
    if name == "darwin":
        return MACOS
    if name.startswith("win"):
        return WINDOWS
    return LINUX


def describe_row(row: ModelRow) -> str:
    """``provider[/endpoint]:model``."""
    endpoint = "" if row.endpoint is None else f"/{row.endpoint}"
    return f"{row.provider.value}{endpoint}:{row.model}"


def models_of(routing: ModelConfig) -> dict[str, str]:
    """Each evaluated role's own row, described."""
    return {role.value: describe_row(next(iter(routing.chain(role)))) for role in EVALUATED_ROLES}


# --------------------------------------------------------------------------- composition


class EvalLedger:
    """The month's stored spend (read-only) plus this run's, kept in memory: the cap holds."""

    def __init__(self, stored: CostLedger) -> None:
        """Read the month's spend from ``stored``; never write to it."""
        self._stored = stored
        self.entries: list[CostEntry] = []

    def month_to_date(self, month: str) -> int:
        """The stored spend of ``month`` plus this run's."""
        own = sum(entry.cost_micro_eur for entry in self.entries if entry.month == month)
        return self._stored.month_to_date(month) + own

    def record(self, entry: CostEntry) -> None:
        """Keep ``entry`` in memory."""
        self.entries.append(entry)

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        """Nothing: the harness never hits a cache."""

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        """The stored breakdown only.

        This run's spend is left out on purpose: the breakdown feeds the app's cost report,
        which the harness never shows, while the cap check reads :meth:`month_to_date`, which
        does include it.
        """
        return self._stored.breakdown(month)


def host_side(url: str) -> str:
    """``url`` with ``host.docker.internal`` read as ``localhost``: the harness runs on the host."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != CONTAINER_HOST:
        return url
    netloc = HOST_SIDE if parts.port is None else f"{HOST_SIDE}:{parts.port}"
    return urlunsplit(parts._replace(netloc=netloc))


def host_db_key(settings: "Settings") -> str:
    """The database key as the companion reads it: ``PROPULSE_DB_KEY``, else the keychain.

    Only the database key: the keychain is not read when the environment holds it.

    Raises:
        SystemExit: The keychain is unsafe or unreadable, or holds no database key.
    """
    if settings.db_key is not None:
        return settings.db_key.get_secret_value()
    import keyring

    from companion.keys import CustodyError, get_or_create_db_key

    try:
        return get_or_create_db_key(keyring.get_keyring(), may_create=False)
    except CustodyError as error:
        raise SystemExit(f"{error.problem}. Remedy: {error.remedy}") from None


def host_settings(data_dir: Path) -> "Settings":  # pragma: no cover - reads the keychain
    """The app's settings as the host sees them: the keys from the environment or the keychain.

    Raises:
        SystemExit: The keychain is unsafe or unreadable, or holds no database key.
    """
    import keyring

    from companion.keys import CustodyError, ensure_safe_backend, read_anthropic_api_key
    from propulse.config.settings import Settings

    settings = Settings()
    db_key = host_db_key(settings)
    anthropic = settings.anthropic_api_key
    if anthropic is None:
        try:
            backend = keyring.get_keyring()
            ensure_safe_backend(backend)
            found = read_anthropic_api_key(backend)
            anthropic = None if found is None else SecretStr(found)
        except CustodyError as error:
            raise SystemExit(f"{error.problem}. Remedy: {error.remedy}") from None
    return settings.model_copy(
        update={
            "db_key": SecretStr(db_key),
            "data_dir": data_dir,
            "anthropic_api_key": anthropic,
            "lmstudio_base_url": host_side(settings.lmstudio_base_url),
            "ollama_base_url": host_side(settings.ollama_base_url),
        }
    )


def build_rig(  # pragma: no cover - needs the real store
    settings: "Settings", sessions: "StoreSessions", routing: ModelConfig
) -> Rig:
    """The real composition on the read-only store: the gateway, the stage and the Ensemble.

    Raises:
        SystemExit: No CV is imported.
    """
    from propulse.adapters.llm import build_gateway
    from propulse.adapters.store import (
        StoreAdaptations,
        StoreCostLedger,
        StoreInputs,
        StoreRejections,
        StoreScores,
    )
    from propulse.config.models import CallBudgets
    from propulse.config.pricing import load_pricing
    from propulse.ensemble import Ensemble
    from propulse.pipeline.stages.adapt import AdaptStage

    pricing = load_pricing()
    pricing.require_models(routing)
    ledger = EvalLedger(StoreCostLedger(sessions))
    gateway = build_gateway(settings, routing, ledger=ledger, pricing=pricing)
    budgets = CallBudgets.of(routing)
    inputs = StoreInputs(sessions)
    cv = inputs.current()
    if cv is None:
        raise SystemExit("no CV is imported yet: run `uv run python -m companion cv import`")
    stage = AdaptStage(
        gateway,
        inputs=inputs,
        scores=StoreScores(sessions),
        adaptations=StoreAdaptations(sessions),
        rejections=StoreRejections(sessions),
        ledger=ledger,
        call_budget_s=budgets.adapt,
        chain_version=chain_version(routing, LlmRole.CV_ADAPTER),
        extractor_budget_s=budgets.extract,
        extractor_chain_version=chain_version(routing, LlmRole.CLAIM_EXTRACTOR),
    )
    source = CorpusSource(stage)
    ensemble = Ensemble(
        source,
        gateway=gateway,
        budgets={**budgets.ensemble, LlmRole.CLAIM_EXTRACTOR: budgets.extract},
        chain_versions={
            role: chain_version(routing, role) for role in (*ADAPTER_ROLES.values(), LlmRole.JUDGE)
        },
    )
    return Rig(
        stage=stage,
        source=source,
        ensemble=ensemble,
        judge=gateway_judge(gateway, budgets.ensemble[LlmRole.JUDGE]),
        cv=cv,
        required_claims=required_fingerprints(cv.claim_set, inputs.requirements()),
    )


def _say(message: str) -> None:
    """Write progress to the console, even while stdout is redirected away from the audit."""
    console = sys.__stdout__
    if console is not None:
        console.write(message + "\n")
        console.flush()


def _progress(total: int) -> Callable[[int, OfferOutcome], None]:
    def show(number: int, outcome: OfferOutcome) -> None:
        def shown(scores: CriterionScores | None) -> str:
            return "unscored" if scores is None else f"{scores.aggregate:.1f}"

        fallback = " (fallback)" if outcome.ensemble_fallback else ""
        fallback += " (ensemble error)" if outcome.ensemble_error else ""
        fallback += " (baseline error)" if outcome.baseline_error else ""
        _say(
            f"  offer {number}/{total} {outcome.offer_id}: baseline {shown(outcome.baseline)}, "
            f"ensemble {shown(outcome.ensemble)}{fallback}, {outcome.ensemble_ms / MS_PER_S:.0f} s"
        )

    return show


def _s(ms: int) -> str:
    return f"{ms / MS_PER_S:.0f} s"


def summary_lines(results: EvalResults, out: Path) -> list[str]:
    """What the console shows once the results are written: numbers only."""
    base, ens = results.baseline, results.ensemble
    return [
        f"scored {results.scored_offers} of {results.corpus_size} offers on {results.platform}",
        f"  baseline aggregate {base.aggregate:.1f}, median {_s(base.latency_median_ms)}",
        (
            f"  ensemble aggregate {ens.aggregate:.1f}, median {_s(ens.latency_median_ms)}, "
            f"P95 {_s(ens.latency_p95_ms)}"
        ),
        (
            f"  ensemble win rate {results.ensemble_win_rate:.0%}, "
            f"fallbacks {results.ensemble_fallbacks}, ensemble errors {results.ensemble_errors}, "
            f"baseline errors {results.baseline_errors}"
        ),
        (
            f"  unscored: baseline {results.baseline_unscored}, ensemble "
            f"{results.ensemble_unscored}; slow calls {results.slow_path_count}, fallback rows "
            f"{results.fallback_used_count}"
        ),
        "  the scoring Judge picked the Ensemble's winner: a positive result is an upper bound",
        f"written to {out}; check it with: uv run python scripts/eval_gate.py",
    ]


def _refuse(message: str, code: int = EXIT_FAILED) -> int:
    """Print ``message`` on stderr and answer ``code``."""
    print(f"eval: {message}", file=sys.stderr)  # noqa: T201 - a CLI's output
    return code


def _fields(err: ValidationError) -> str:
    """The fields a validation error names, never the values it echoes."""
    return ", ".join(sorted({".".join(str(part) for part in item["loc"]) for item in err.errors()}))


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - needs the real store
    """Run the evaluation and write the results file."""
    from companion.launcher import resolve_host_data_dir
    from propulse.adapters.store import StoreSessions, build_engine
    from propulse.config.models import ModelConfigError, load_model_config
    from propulse.config.providers import load_endpoints
    from propulse.config.settings import DB_FILE_NAME
    from propulse.ports.errors import StoreError

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", type=Path, help="the corpus directory")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the results file")
    args = parser.parse_args(argv)

    data_dir = resolve_host_data_dir(os.environ)
    corpus_dir: Path = args.corpus or data_dir / CORPUS_SUBDIR
    try:
        corpus = load_corpus(corpus_dir)
    except CorpusError as err:
        return _refuse(str(err), EXIT_CORPUS)
    db_path = data_dir / DB_FILE_NAME
    if not db_path.is_file():  # checked before the keychain is read
        return _refuse(f"no store at {db_path}: start ProPulse once first")
    try:
        routing = load_model_config(endpoints=load_endpoints())
    except ModelConfigError as err:
        return _refuse(str(err))
    settings = host_settings(data_dir)
    if settings.db_key is None:
        return _refuse("no database key: set PROPULSE_DB_KEY or restore the keychain item")
    engine = build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
    try:
        rig = build_rig(settings, StoreSessions(engine), routing)
        _say(f"evaluating {len(corpus)} offers: baseline, then Ensemble, each scored by the Judge")
        with contextlib.redirect_stdout(io.StringIO()):  # the audit lines stay out of the way
            results = evaluate(
                rig,
                corpus,
                platform=platform_of(),
                models=models_of(routing),
                config_hashes=tracked_hashes(config=routing),
                on_offer=_progress(len(corpus)),
            )
    except CostCapAbort as err:
        return _refuse(f"stopped, nothing written: {err}. Raise the cap or wait for next month")
    except NothingScoredError as err:
        return _refuse(f"nothing written: {err}")
    except ValidationError as err:
        return _refuse(
            f"nothing written: the results are not valid ({_fields(err)}); at least "
            f"{MIN_CORPUS_SIZE} offers must be scored on both arms"
        )
    except (StoreError, ModelConfigError, OSError) as err:
        return _refuse(f"nothing written: {type(err).__name__}: {err}")
    finally:
        engine.dispose()
    write_results(results, args.out)
    for line in summary_lines(results, args.out):
        _say(line)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
