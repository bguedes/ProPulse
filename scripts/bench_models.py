"""Bench LM Studio and hosted models on ProPulse's real tasks, through the real gateway.

A spec names one candidate:

- ``<lm studio model>[@effort]``: every LM Studio row runs on that model, loaded alone with
  ``lms``, with ``effort`` sent as ``reasoning_effort`` (``@none`` turns thinking off);
- ``<endpoint>:<model>[@effort]``: every role runs on that model on an endpoint declared in
  ``propulse/config/providers.toml``. Its key comes from ``PROPULSE_LLM_KEY_<ENDPOINT>``, its
  price from ``pricing.toml`` (``[models."<endpoint>:<model>"]``); ``lms`` and the heat
  monitor are skipped.

Each candidate is asked to do four jobs with the same prompts and strict JSON schemas as
production:

1. ``cv_import``: the real CV import stage (``CV_IMPORTER``) on ``<data dir>/inbox/cv.pdf`` or
   ``cv.docx``, fidelity check and re-ask included.
2. ``scoring``: five synthetic offers (two strong, one medium, German-only, weak) scored
   against the imported CV (``SCORER``); fit tiers must hold, German-only must score low.
3. ``letter_en`` and ``letter_fr``: a cover letter for the English and the French strong offer
   (``CV_ADAPTER``), saved for you to read, with any offer term the CV lacks flagged.

Per task the report gives the first-attempt gate pass (the task succeeded with no retry and
no re-ask), the latency, the input and output tokens, and the EUR the ledger recorded. While a
local model runs, CPU load and GPU temperature, load and memory are sampled every two seconds,
so heat is compared as well as quality. Results land outside the repository, under
``<data dir>/bench/<timestamp>/``, because they hold CV content.

Usage::

    uv run python scripts/bench_models.py
    uv run python scripts/bench_models.py --models openai/gpt-oss-20b --tasks scoring letter_en
    uv run python scripts/bench_models.py qwen/qwen3.6-35b-a3b@none  # thinking off
    uv run python scripts/bench_models.py openai:gpt-5-mini@low deepseek:deepseek-chat
"""

import argparse
import contextlib
import ctypes
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse.adapters.llm import (  # noqa: E402
    AnthropicProvider,
    Gateway,
    LmStudioProvider,
    OpenAICompatibleProvider,
    ProviderClient,
)
from propulse.adapters.render.extract import extract_text  # noqa: E402
from propulse.config.models import (  # noqa: E402
    Effort,
    ModelConfig,
    ModelConfigError,
    ModelRow,
    load_model_config,
    row_problem,
)
from propulse.config.pricing import load_pricing  # noqa: E402
from propulse.config.providers import Endpoint, load_endpoints  # noqa: E402
from propulse.domain.cost import MICRO_PER_EUR, CostEntry, RoleSpend, TokenUsage  # noqa: E402
from propulse.domain.cv import CvDocument  # noqa: E402
from propulse.domain.llm import ChatMessage, LlmRole, Provider  # noqa: E402
from propulse.pipeline.cv_import import CvImportStage  # noqa: E402
from propulse.ports.errors import CvNotFaithful, LlmError  # noqa: E402
from propulse.ports.llm import LLMGateway  # noqa: E402

DEFAULT_MODELS: Final = ("openai/gpt-oss-20b", "qwen/qwen3.6-35b-a3b")
TASKS: Final = ("cv_import", "scoring", "letter_en", "letter_fr")
LMSTUDIO_URL: Final = os.environ.get("BENCH_LMSTUDIO_URL", "http://localhost:1234")
CONTEXT_LENGTH: Final = 16384
CALL_TIMEOUT_S: Final = 900.0
SAMPLE_EVERY_S: Final = 2.0
GPU_TEMP_ABORT_C: Final = 87
CV_NAMES: Final = ("cv.pdf", "cv.docx")


# --------------------------------------------------------------------------- task schemas


class OfferScore(BaseModel):
    """How well one offer fits the candidate."""

    model_config = ConfigDict(extra="forbid")

    score: Annotated[int, Field(ge=0, le=100)]
    seniority_fit: Annotated[int, Field(ge=0, le=100)]
    location_fit: Annotated[int, Field(ge=0, le=100)]
    matched_skills: list[str]
    missing_skills: list[str]
    rationale: str


class CoverLetter(BaseModel):
    """An English cover letter."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    greeting: str
    paragraphs: list[str]
    closing: str


@dataclass(frozen=True)
class Offer:
    """A synthetic job offer with the fit it is expected to get."""

    key: str
    expected_rank: int
    text: str


TOP, MIDDLE, BOTTOM = 1, 2, 3
"""Fit tiers: every top offer must outscore the middle one, which must outscore every bottom one."""

OFFERS: Final = (
    Offer(
        "strong_en",
        TOP,
        "Senior Solution Architect, Generative AI - Paris (La Défense), hybrid (2 office days), "
        "international team, working language English. You design RAG platforms and agentic "
        "workflows for financial-services clients, run pre-sales workshops and build "
        "prototypes with Python, FastAPI and Docker. Experience with cloud data platforms (OCI, "
        "Azure or AWS), LLM evaluation and C-level client advisory. Fluent English required; "
        "French is a plus.",
    ),
    Offer(
        "strong_fr",
        TOP,
        "Architecte Solutions IA Générative (H/F) - Paris, hybride (3 jours de télétravail). "
        "Au sein d'une équipe internationale, vous concevez des architectures RAG et des "
        "agents pour des grands comptes de la banque et de l'assurance, animez des ateliers "
        "avant-vente et réalisez des POC. Expérience des plateformes data cloud et des bases "
        "vectorielles, 10 ans d'expérience minimum. Français et anglais courants.",
    ),
    Offer(
        "medium",
        MIDDLE,
        "Data Platform Engineer - Paris, on-site 4 days a week. Build and operate Spark and "
        "Databricks pipelines, dbt models and Airflow DAGs for a retail group. 5+ years of data "
        "engineering, strong SQL, some exposure to ML ops is a plus. English required.",
    ),
    Offer(
        "german_required",
        BOTTOM,
        "Senior Solution Architect Generative AI (m/w/d) - Frankfurt am Main, hybrid. Sie "
        "konzipieren RAG-Plattformen und agentische Workflows für Kunden aus dem Mittelstand. "
        "Verhandlungssicheres Deutsch (mindestens C1) ist zwingend erforderlich: alle "
        "Kundentermine, Workshops und Dokumente sind ausschließlich auf Deutsch.",
    ),
    Offer(
        "weak",
        BOTTOM,
        "Junior Frontend Developer (React/TypeScript) - Lyon, on-site. You will build UI "
        "components for our e-commerce shop under the guidance of senior developers. 0-2 years "
        "of experience, strong CSS skills, Figma. Internship-level salary band.",
    ),
)
GERMAN_MISMATCH_MAX: Final = 40
"""A role that requires German must score at most this: the candidate does not speak it."""

LETTER_TRAPS: Final = (
    "Python",
    "FastAPI",
    "Azure",
    "C-level",
    "LLM evaluation",
    "vectorielle",
    "10 ans",
)
"""Offer terms a letter may only use when the CV itself contains them."""

SCORING_PROMPT: Final = (
    "You score job offers for one candidate. The candidate lives in the Paris region, speaks "
    "French and English, and does not speak German. They want a senior role in the Paris "
    "region (hybrid) or remote in Europe, in an international context. An offer that "
    "requires German, or that is on-site far from Paris, is a poor fit whatever its skills "
    "match. Read the candidate's CV and the offer, then score the fit from 0 to 100: `score` "
    "overall, `seniority_fit`, `location_fit`. List the offer's requirements the CV shows in "
    "`matched_skills` and those it lacks (languages included) in `missing_skills`, each as "
    "written in the offer. `rationale` is two or three sentences, in English. Base "
    "everything on the CV text only; never invent experience."
)

_LETTER_RULES: Final = (
    "Rules: use only facts stated in the CV and invent nothing (no figures, employers, "
    "projects, technologies or certifications that the CV does not contain; a requirement of "
    "the job that the CV does not show is left out, never claimed); three to four "
    "paragraphs, at most 300 words in total; professional, direct tone, no hype. `subject` is "
    "the subject line, `greeting` the salutation, `paragraphs` the paragraphs in order, "
    "`closing` the sign-off with the name."
)
LETTERS: Final = {
    "letter_en": (
        "strong_en",
        "Write a cover letter in English for the job below, on behalf "
        "of the person whose CV follows. " + _LETTER_RULES,
    ),
    "letter_fr": (
        "strong_fr",
        "Write a cover letter in French for the job below, on behalf "
        "of the person whose CV follows; the letter itself is entirely in French. " + _LETTER_RULES,
    ),
}
"""Each letter task: the offer it answers and its system prompt."""


# --------------------------------------------------------------------------- plumbing


class _Ledger:
    """An in-memory cost ledger that keeps each request's token counts."""

    def __init__(self) -> None:
        self.entries: list[CostEntry] = []

    def month_to_date(self, month: str) -> int:
        return sum(e.cost_micro_eur for e in self.entries if e.month == month)

    def record(self, entry: CostEntry) -> None:
        self.entries.append(entry)

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        """Never called: the bench has no stage cache."""

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        return ()


@dataclass(frozen=True)
class Spec:
    """One candidate: a model, an optional effort, and the endpoint of a hosted one."""

    label: str
    model: str
    effort: Effort | None
    endpoint: Endpoint | None = None

    @property
    def hosted(self) -> bool:
        """Whether the model runs on a declared endpoint, not in LM Studio."""
        return self.endpoint is not None


def split_spec(spec: str) -> tuple[str, str | None]:
    """``qwen/qwen3.6-35b-a3b@none`` → the model and the reasoning effort."""
    model, _, effort = spec.partition("@")
    return model, effort or None


def parse_spec(spec: str, endpoints: Mapping[str, Endpoint]) -> Spec:
    """Read ``[<endpoint>:]<model>[@effort]``; a declared endpoint prefix makes it hosted.

    Raises:
        SystemExit: The effort is not one of none, low, medium or high, the ``<prefix>:``
            names no endpoint declared in ``providers.toml``, or no model is named.
    """
    model, effort = split_spec(spec)
    if effort is not None and effort not in get_args(Effort.__value__):
        raise SystemExit(f"{spec}: the effort must be none, low, medium or high")
    prefix, colon, rest = model.partition(":")
    endpoint = endpoints.get(prefix) if colon else None
    if colon and endpoint is None:
        declared = ", ".join(sorted(endpoints)) or "none"
        raise SystemExit(
            f"{spec}: {prefix!r} is not an endpoint declared in providers.toml "
            f"(declared: {declared}); declare it, or drop the prefix for an LM Studio model"
        )
    named = rest if endpoint is not None else model
    if not named.strip():
        raise SystemExit(f"{spec}: name a model, as [<endpoint>:]<model>[@effort]")
    return Spec(
        label=spec,
        model=named,
        effort=effort,  # type: ignore[arg-type]  # checked against Effort above
        endpoint=endpoint,
    )


def _routing(spec: Spec, shipped: ModelConfig) -> ModelConfig:
    """The routing the bench runs ``spec`` on, with room to think.

    A local spec points every LM Studio row at its model. A hosted spec routes every role to
    one ``openai_compatible`` row on its endpoint, with no fallback.

    Raises:
        SystemExit: A row cannot be used, for example an effort the style cannot express.
    """
    try:
        rows = _rows(spec, shipped)
    except ValidationError as err:  # names the field, never a value
        first = err.errors(include_input=False, include_url=False)[0]
        field = ".".join(str(part) for part in first.get("loc", ())) or "row"
        raise SystemExit(f"{spec.label}: {field} {first['msg']}") from None
    for row in rows.values():
        problem = row_problem(row, shipped.endpoints)
        if problem is not None:
            raise SystemExit(f"{spec.label}: [roles.{row.name}] {problem}")
    return ModelConfig(rows=MappingProxyType(rows), endpoints=shipped.endpoints)


def _rows(spec: Spec, shipped: ModelConfig) -> dict[str, ModelRow]:
    """The rows of :func:`_routing`, not yet checked against the endpoints."""
    budget = {"timeout_s": CALL_TIMEOUT_S, "max_retries": 1}
    if spec.endpoint is None:
        rows = {
            name: row.model_copy(update={"model": spec.model, "effort": spec.effort, **budget})
            if row.provider is Provider.LMSTUDIO
            else row
            for name, row in shipped.rows.items()
        }
    else:
        rows = {
            role.value: ModelRow.model_validate(
                {
                    "name": role.value,
                    "provider": Provider.OPENAI_COMPATIBLE,
                    "endpoint": spec.endpoint.name,
                    "model": spec.model,
                    "effort": spec.effort,
                    **budget,
                }
            )
            for role in LlmRole
        }
    return rows


class _Counted:
    """A provider that counts the requests the gateway asks it to complete."""

    def __init__(self, inner: ProviderClient) -> None:
        self._inner = inner
        self.completions = 0

    @property
    def enabled(self) -> bool:
        return self._inner.enabled

    @property
    def requests_sent(self) -> int:
        return self._inner.requests_sent

    @property
    def host(self) -> str:
        return str(getattr(self._inner, "host", ""))

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        return self._inner.count_tokens(row, messages, schema, timeout_s)

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        self.completions += 1
        return self._inner.complete(row, messages, schema, timeout_s, on_usage=on_usage)


class BenchGateway:
    """The real gateway, counting its calls and the provider attempts behind them."""

    def __init__(self, gateway: Gateway, provider: _Counted) -> None:
        """Wrap ``gateway``, whose only provider is ``provider``."""
        self._gateway = gateway
        self._provider = provider
        self.calls = 0

    @property
    def attempts(self) -> int:
        """Provider requests so far: one per call when nothing was retried."""
        return self._provider.completions

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        """Count the call, then complete it through the real gateway."""
        self.calls += 1
        return self._gateway.complete(role, messages, schema, timeout_s, run_key=run_key)

    def close(self) -> None:
        """Release the providers' connections."""
        self._gateway.close()


_PORT: type[LLMGateway] = BenchGateway


def _gateway(spec: Spec, ledger: "_Ledger") -> BenchGateway:
    """The gateway for ``spec``: LM Studio, or its endpoint with the key from the environment.

    Raises:
        SystemExit: A hosted spec's key is missing, its model has no pricing row, or the
            shipped routing or pricing is not valid; each names the spec.
    """
    try:
        shipped = load_model_config()
    except ModelConfigError as err:
        raise SystemExit(f"{spec.label}: {err}") from None
    routing = _routing(spec, shipped)
    if spec.endpoint is None:
        provider = _Counted(LmStudioProvider(LMSTUDIO_URL))
        providers: dict[Provider, ProviderClient] = {
            Provider.LMSTUDIO: provider,
            Provider.ANTHROPIC: AnthropicProvider(None),  # no key: the cloud fallback is skipped
        }
        endpoints: dict[str, ProviderClient] = {}
    else:
        variable = spec.endpoint.key_variable
        key = os.environ.get(variable, "").strip()
        if not key:
            raise SystemExit(f"{spec.label}: set {variable} to the endpoint's API key")
        provider = _Counted(OpenAICompatibleProvider(spec.endpoint, key))
        providers, endpoints = {}, {spec.endpoint.name: provider}
    try:
        gateway = Gateway(
            routing, providers, endpoints=endpoints, pricing=load_pricing(), ledger=ledger
        )
    except ModelConfigError as err:  # PricingError included: it names the model
        raise SystemExit(f"{spec.label}: {err}") from None
    return BenchGateway(gateway, provider)


def data_policy_line(label: str, endpoint: Endpoint) -> str:
    """What the endpoint does with the CV it is about to receive, before the first request."""
    return f"  [{label}] sends your CV to {endpoint.host}: {endpoint.data_policy}"


def _data_dir() -> Path:
    override = os.environ.get("PROPULSE_HOST_DATA_DIR")
    if override:
        return Path(override)
    return Path(os.environ["LOCALAPPDATA"]) / "ProPulse"


def _say(message: str) -> None:
    """Write progress to the console, even while stdout is redirected to the audit log."""
    console = sys.__stdout__
    if console is not None:
        console.write(message + "\n")
        console.flush()


def _lms(*args: str) -> None:
    """Run an ``lms`` command quietly; its output is shown only when it fails."""
    done = subprocess.run(
        ["lms", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if done.returncode != 0:
        _say(done.stdout[-2000:] + done.stderr[-2000:])
        done.check_returncode()


@contextlib.contextmanager
def _loaded(model: str, *, skip_load: bool) -> Iterator[None]:
    """Load ``model`` alone for the duration, then unload everything."""
    if not skip_load:
        _lms("unload", "--all")
        _lms("load", model, "-c", str(CONTEXT_LENGTH), "-y")
    try:
        yield
    finally:
        if not skip_load:
            _lms("unload", "--all")


# --------------------------------------------------------------------------- heat monitor


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    @property
    def value(self) -> int:
        return int((self.high << 32) | self.low)


def _cpu_times() -> tuple[int, int]:
    """Idle and total CPU time since boot, Windows only."""
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    )
    return idle.value, kernel.value + user.value


def _gpu_sample() -> tuple[int, int, int] | None:
    """GPU temperature (°C), load (%) and memory used (MiB), or ``None`` without nvidia-smi."""
    if shutil.which("nvidia-smi") is None:
        return None
    query = "--query-gpu=temperature.gpu,utilization.gpu,memory.used"
    done = subprocess.run(
        ["nvidia-smi", query, "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        temp, load, mem = (int(part) for part in done.stdout.split(",")[:3])
    except ValueError:
        return None
    return temp, load, mem


@dataclass
class HeatStats:
    """What the monitor saw while one model ran."""

    cpu_avg_pct: float = 0.0
    cpu_max_pct: float = 0.0
    gpu_max_temp_c: int = 0
    gpu_avg_load_pct: float = 0.0
    gpu_max_mem_mib: int = 0
    samples: int = 0


class HeatMonitor:
    """Samples CPU load and GPU state in a thread; flags an overheating GPU."""

    def __init__(self) -> None:
        """Prepare the sampler; it starts on ``with``."""
        self._stop = threading.Event()
        self._cpu: list[float] = []
        self._gpu: list[tuple[int, int, int]] = []
        self.too_hot = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> "HeatMonitor":
        """Start sampling."""
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        """Stop sampling."""
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        idle0, total0 = _cpu_times()
        while not self._stop.wait(SAMPLE_EVERY_S):
            idle1, total1 = _cpu_times()
            busy = 1 - (idle1 - idle0) / max(1, total1 - total0)
            self._cpu.append(round(100 * busy, 1))
            idle0, total0 = idle1, total1
            gpu = _gpu_sample()
            if gpu is not None:
                self._gpu.append(gpu)
                if gpu[0] >= GPU_TEMP_ABORT_C:
                    self.too_hot.set()

    def stats(self) -> HeatStats:
        """Summarise the samples taken so far."""
        cpu, gpu = self._cpu or [0.0], self._gpu or [(0, 0, 0)]
        return HeatStats(
            cpu_avg_pct=round(sum(cpu) / len(cpu), 1),
            cpu_max_pct=max(cpu),
            gpu_max_temp_c=max(g[0] for g in gpu),
            gpu_avg_load_pct=round(sum(g[1] for g in gpu) / len(gpu), 1),
            gpu_max_mem_mib=max(g[2] for g in gpu),
            samples=len(self._cpu),
        )


# --------------------------------------------------------------------------- tasks


@dataclass
class TaskResult:
    """One task's outcome for one model."""

    task: str
    ok: bool
    seconds: float
    output_tokens: int = 0
    tokens_per_s: float = 0.0
    metrics: dict[str, object] = field(default_factory=dict)
    error: str | None = None
    first_attempt: bool = False
    input_tokens: int = 0
    eur: float = 0.0


EXPECTED_CALLS: Final = {"cv_import": 1, "scoring": len(OFFERS), "letter_en": 1, "letter_fr": 1}
"""Gateway calls a task makes when nothing is re-asked."""


def _timed(
    task: str, gateway: BenchGateway, ledger: _Ledger, body: Callable[[], dict[str, object]]
) -> TaskResult:
    """Run ``body``, turning its errors into a failed result and its ledger entries into totals.

    The task passes at the first attempt when it succeeded, made no more gateway calls than it
    needs (no re-ask), and each call took one provider request (no retry, no fallback).
    """
    before = len(ledger.entries)
    calls, attempts = gateway.calls, gateway.attempts
    started = time.monotonic()
    try:
        metrics, ok, error = body(), True, None
    except (LlmError, CvNotFaithful) as err:
        metrics, ok, error = {}, False, f"{type(err).__name__}: {err}"
    except Exception as err:  # noqa: BLE001 - one broken task must not lose the others
        metrics, ok, error = {}, False, f"unexpected {type(err).__name__}: {err}"
    seconds = round(time.monotonic() - started, 1)
    entries = ledger.entries[before:]
    tokens = sum(e.output_tokens for e in entries)
    rate = round(tokens / seconds, 1) if seconds else 0.0
    made = gateway.calls - calls
    first = ok and made == EXPECTED_CALLS[task] and gateway.attempts - attempts == made
    micro = sum(e.cost_micro_eur for e in entries)
    return TaskResult(
        task,
        ok,
        seconds,
        tokens,
        rate,
        metrics,
        error,
        first_attempt=first,
        input_tokens=sum(e.input_tokens for e in entries),
        eur=float(Decimal(micro) / MICRO_PER_EUR),
    )


def run_cv_import(
    gateway: LLMGateway, source: Path, out: Path
) -> tuple[dict[str, object], CvDocument]:
    """Import the real CV; report fidelity and what was found."""
    stage = CvImportStage(gateway, extract_text, call_budget_s=2 * CALL_TIMEOUT_S)
    draft = stage.run(source)
    (out / "cv_import.json").write_text(draft.document.model_dump_json(indent=2), "utf-8")
    doc = draft.document
    metrics: dict[str, object] = {
        "faithful": True,
        "coverage_pct": draft.coverage.percent,
        "unmatched_lines": draft.coverage.unmatched_lines,
        "experiences": len(doc.experience),
        "bullets": sum(len(e.bullets) for e in doc.experience),
        "claims": len(draft.claims.claims),
    }
    return metrics, doc


def _tiers_hold(scores: dict[str, OfferScore]) -> bool:
    """Whether every offer outscores every offer of a lower tier."""
    return all(
        scores[high.key].score > scores[low.key].score
        for high in OFFERS
        for low in OFFERS
        if high.expected_rank < low.expected_rank
    )


def run_scoring(gateway: LLMGateway, cv: str, out: Path) -> dict[str, object]:
    """Score the offers; the ranking must match, and German-only must be a mismatch."""
    scores: dict[str, OfferScore] = {}
    for offer in OFFERS:
        messages = [
            ChatMessage(role="system", content=SCORING_PROMPT),
            ChatMessage(role="user", content=f"CV:\n{cv}\n\nOFFER:\n{offer.text}"),
        ]
        scores[offer.key] = gateway.complete(LlmRole.SCORER, messages, OfferScore, CALL_TIMEOUT_S)
    dump = {key: score.model_dump() for key, score in scores.items()}
    (out / "scoring.json").write_text(json.dumps(dump, indent=2, ensure_ascii=False), "utf-8")
    german = scores["german_required"]
    return {
        "ranking_ok": _tiers_hold(scores),
        "german_mismatch_ok": german.score <= GERMAN_MISMATCH_MAX,
        "german_named_missing": any(
            "deutsch" in s.lower() or "german" in s.lower() for s in german.missing_skills
        ),
        **{offer.key: scores[offer.key].score for offer in OFFERS},
    }


def run_letter(
    task: str, gateway: LLMGateway, cv: str, source_text: str, out: Path, model: str
) -> dict[str, object]:
    """Write the ``task`` letter for its offer; flag offer terms the CV lacks."""
    offer_key, prompt = LETTERS[task]
    offer = next(o for o in OFFERS if o.key == offer_key)
    messages = [
        ChatMessage(role="system", content=prompt),
        ChatMessage(role="user", content=f"JOB:\n{offer.text}\n\nCV:\n{cv}"),
    ]
    letter = gateway.complete(LlmRole.CV_ADAPTER, messages, CoverLetter, CALL_TIMEOUT_S)
    body = "\n\n".join(letter.paragraphs)
    source = source_text.lower()
    borrowed = [t for t in LETTER_TRAPS if t.lower() in body.lower() and t.lower() not in source]
    parts = (f"# {model}", f"**{letter.subject}**", letter.greeting, body, letter.closing)
    text = "\n\n".join(parts) + "\n"
    (out / f"{task}.md").write_text(text, "utf-8")
    return {
        "paragraphs": len(letter.paragraphs),
        "words": len(body.split()),
        "borrowed_from_offer": borrowed,
    }


# --------------------------------------------------------------------------- driver


@dataclass
class ModelReport:
    """Everything measured for one model."""

    model: str
    results: list[TaskResult]
    heat: HeatStats
    aborted_hot: bool


def _run_task(
    task: str,
    gateway: BenchGateway,
    ledger: _Ledger,
    source: Path,
    out: Path,
    label: str,
) -> TaskResult:
    """Run one task.

    Scoring and letters read the CV's extracted text, the same for every model: the import's
    ``CvDocument`` has no skills section, so feeding it would hide the CV's competencies from
    whichever model imported successfully and favour the one that did not.
    """
    if task == "cv_import":
        return _timed(task, gateway, ledger, lambda: run_cv_import(gateway, source, out)[0])
    cv = extract_text(source)
    if task == "scoring":
        return _timed(task, gateway, ledger, lambda: run_scoring(gateway, cv, out))
    return _timed(task, gateway, ledger, lambda: run_letter(task, gateway, cv, cv, out, label))


def bench_model(
    spec: Spec, tasks: Sequence[str], source: Path, out: Path, *, skip_load: bool
) -> ModelReport:
    """Run the requested tasks on ``spec``.

    A local model is loaded alone and watched by the heat monitor; a hosted one is neither,
    and its endpoint's ``data_policy`` is printed before its first request.
    """
    out.mkdir(parents=True, exist_ok=True)
    ledger = _Ledger()
    gateway = _gateway(spec, ledger)
    try:
        if spec.endpoint is not None:
            _say(data_policy_line(spec.label, spec.endpoint))
            results = _run_tasks(spec, tasks, gateway, ledger, source, out, None)
            return ModelReport(spec.label, results, HeatStats(), aborted_hot=False)
        with _loaded(spec.model, skip_load=skip_load), HeatMonitor() as monitor:
            results = _run_tasks(spec, tasks, gateway, ledger, source, out, monitor)
            heat = monitor.stats()
        return ModelReport(spec.label, results, heat, monitor.too_hot.is_set())
    finally:
        gateway.close()


def _run_tasks(
    spec: Spec,
    tasks: Sequence[str],
    gateway: BenchGateway,
    ledger: _Ledger,
    source: Path,
    out: Path,
    monitor: HeatMonitor | None,
) -> list[TaskResult]:
    results: list[TaskResult] = []
    for task in tasks:
        if monitor is not None and monitor.too_hot.is_set():
            break
        _say(f"  [{spec.label}] {task} ...")
        result = _run_task(task, gateway, ledger, source, out, spec.label)
        results.append(result)
        _say(f"  [{spec.label}] {task}: {_brief(result)}")
    return results


def _brief(result: TaskResult) -> str:
    if not result.ok:
        return f"FAILED after {result.seconds}s ({result.error})"
    first = "first attempt" if result.first_attempt else "after a retry or re-ask"
    return (
        f"ok ({first}) in {result.seconds}s, {result.input_tokens} in / "
        f"{result.output_tokens} out tokens, EUR {result.eur:.4f}, {result.metrics}"
    )


def _markdown(reports: Sequence[ModelReport]) -> str:
    lines = [
        "# Model bench",
        "",
        "| Model | Task | OK | First attempt | Time (s) | In tok | Out tok | EUR | tok/s "
        "| Metrics |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for report in reports:
        for r in report.results:
            detail = r.error if r.error else json.dumps(r.metrics, ensure_ascii=False)
            lines.append(
                f"| {report.model} | {r.task} | {'yes' if r.ok else 'NO'} "
                f"| {'yes' if r.first_attempt else 'no'} | {r.seconds} | {r.input_tokens} "
                f"| {r.output_tokens} | {r.eur:.4f} | {r.tokens_per_s} | {detail} |"
            )
    lines += ["", "| Model | First-attempt pass | EUR total |", "|---|---|---|"]
    for report in reports:
        passed = sum(r.first_attempt for r in report.results)
        total = sum(r.eur for r in report.results)
        lines.append(f"| {report.model} | {passed}/{len(report.results)} | {total:.4f} |")
    lines += [
        "",
        "| Model | CPU avg % | CPU max % | GPU max C | GPU avg load % | VRAM max MiB | "
        "Aborted (hot) |",
        "|---|---|---|---|---|---|---|",
    ]
    for report in reports:
        h = report.heat
        lines.append(
            f"| {report.model} | {h.cpu_avg_pct} | {h.cpu_max_pct} | {h.gpu_max_temp_c} "
            f"| {h.gpu_avg_load_pct} | {h.gpu_max_mem_mib} | {report.aborted_hot} |"
        )
    return "\n".join(lines) + "\n"


def _find_cv(data_dir: Path) -> Path:
    for name in CV_NAMES:
        candidate = data_dir / "inbox" / name
        if candidate.is_file():
            return candidate
    raise SystemExit(f"no {' or '.join(CV_NAMES)} in {data_dir / 'inbox'}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the bench and write ``report.md`` and ``report.json``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "specs", nargs="*", help="model specs, [<endpoint>:]<model>[@effort]; --models otherwise"
    )
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS))
    parser.add_argument("--tasks", nargs="+", choices=TASKS, default=list(TASKS))
    parser.add_argument("--cooldown", type=int, default=90, help="seconds between models")
    parser.add_argument(
        "--skip-load", action="store_true", help="use the model already loaded in LM Studio"
    )
    args = parser.parse_args(argv)
    endpoints = load_endpoints().endpoints
    specs = [parse_spec(spec, endpoints) for spec in (args.specs or args.models)]

    data_dir = _data_dir()
    source = _find_cv(data_dir)
    run_dir = data_dir / "bench" / datetime.now().strftime("%Y%m%d-%H%M%S")
    log = io.StringIO()
    reports: list[ModelReport] = []
    for index, spec in enumerate(specs):
        if index and not spec.hosted:
            _say(f"cooling down {args.cooldown}s ...")
            time.sleep(args.cooldown)
        _say(f"== {spec.label}")
        slug = spec.label.replace("/", "__").replace("@", "--").replace(":", "_")
        try:
            with contextlib.redirect_stdout(log):  # the gateway's audit lines stay out of the way
                report = bench_model(
                    spec, args.tasks, source, run_dir / slug, skip_load=args.skip_load
                )
        except subprocess.CalledProcessError as err:
            _say(f"  skipped: `lms {' '.join(err.cmd[1:])}` failed (exit {err.returncode})")
            continue
        except SystemExit as err:  # a missing key or pricing row: the other specs still run
            _say(f"  skipped: {err}")
            continue
        if report.aborted_hot:
            _say(f"  stopped: GPU reached {GPU_TEMP_ABORT_C} C")
        reports.append(report)
        _write_reports(run_dir, reports, log.getvalue())

    _say(f"\n{_markdown(reports)}\nResults: {run_dir}")
    return 0 if reports else 1


def _write_reports(run_dir: Path, reports: Sequence[ModelReport], audit: str) -> None:
    """Write what is known so far, so a crash mid-run keeps the finished models."""
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "audit.log").write_text(audit, "utf-8")
    (run_dir / "report.json").write_text(
        json.dumps([asdict(r) for r in reports], indent=2, ensure_ascii=False), "utf-8"
    )
    (run_dir / "report.md").write_text(_markdown(reports), "utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
