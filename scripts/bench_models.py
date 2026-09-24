"""Bench local LM Studio models on ProPulse's real tasks, through the real gateway.

Each candidate model is loaded alone with ``lms``, then asked to do four jobs with the same
prompts, strict JSON schemas, pinned temperature and seed as production:

1. ``cv_import``: the real CV import stage (``CV_IMPORTER``) on ``<data dir>/inbox/cv.pdf`` or
   ``cv.docx``, fidelity check and re-ask included.
2. ``scoring``: five synthetic offers (two strong, one medium, German-only, weak) scored
   against the imported CV (``SCORER``); fit tiers must hold, German-only must score low.
3. ``letter_en`` and ``letter_fr``: a cover letter for the English and the French strong offer
   (``CV_ADAPTER``), saved for you to read, with any offer term the CV lacks flagged.

While a model runs, CPU load and GPU temperature, load and memory are sampled every two
seconds, so heat is compared as well as quality. Results land outside the repository, under
``<data dir>/bench/<timestamp>/``, because they hold CV content.

Usage::

    uv run python scripts/bench_models.py
    uv run python scripts/bench_models.py --models openai/gpt-oss-20b --tasks scoring letter_en
    uv run python scripts/bench_models.py --models qwen/qwen3.6-35b-a3b@none  # thinking off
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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse.adapters.llm import Gateway, LmStudioProvider  # noqa: E402
from propulse.adapters.render.extract import extract_text  # noqa: E402
from propulse.config.models import ModelConfig, load_model_config  # noqa: E402
from propulse.config.pricing import load_pricing  # noqa: E402
from propulse.domain.cost import CostEntry, RoleSpend  # noqa: E402
from propulse.domain.cv import CvDocument  # noqa: E402
from propulse.domain.llm import ChatMessage, LlmRole, Provider  # noqa: E402
from propulse.pipeline.cv_import import CvImportStage  # noqa: E402
from propulse.ports.errors import CvNotFaithful, LlmError  # noqa: E402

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


def _routing(model: str) -> ModelConfig:
    """The shipped routing with every LM Studio row pointed at ``model``, with room to think."""
    shipped = load_model_config()
    rows = {
        name: row.model_copy(update={"model": model, "timeout_s": CALL_TIMEOUT_S, "max_retries": 1})
        if row.provider is Provider.LMSTUDIO
        else row
        for name, row in shipped.rows.items()
    }
    return ModelConfig(rows=MappingProxyType(rows))


class _ReasoningTransport(httpx.BaseTransport):
    """Adds ``reasoning_effort`` to every chat request; the provider itself never sends it.

    LM Studio honours ``reasoning_effort`` (``none`` turns Qwen's thinking off, where the
    ``/no_think`` soft switch and ``chat_template_kwargs`` do not), so the bench can compare a
    reasoning model with and without thinking through the unchanged production provider.
    """

    def __init__(self, effort: str) -> None:
        """Wrap the default network transport."""
        self._effort = effort
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Rewrite the JSON body, then send it."""
        body = json.loads(request.read())
        body["reasoning_effort"] = self._effort
        headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
        rewritten = httpx.Request(
            request.method, request.url, headers=headers, json=body, extensions=request.extensions
        )
        return self._inner.handle_request(rewritten)

    def close(self) -> None:
        """Close the wrapped transport."""
        self._inner.close()


def split_spec(spec: str) -> tuple[str, str | None]:
    """``qwen/qwen3.6-35b-a3b@none`` → the LM Studio model key and the reasoning effort."""
    model, _, effort = spec.partition("@")
    return model, effort or None


def _gateway(model: str, effort: str | None, ledger: _Ledger) -> Gateway:
    transport = None if effort is None else _ReasoningTransport(effort)
    providers = {Provider.LMSTUDIO: LmStudioProvider(LMSTUDIO_URL, transport=transport)}
    return Gateway(_routing(model), providers, pricing=load_pricing(), ledger=ledger)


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


def _timed(task: str, ledger: _Ledger, body: Callable[[], dict[str, object]]) -> TaskResult:
    """Run ``body``, turning its errors into a failed result and its tokens into a rate."""
    before = len(ledger.entries)
    started = time.monotonic()
    try:
        metrics, ok, error = body(), True, None
    except (LlmError, CvNotFaithful) as err:
        metrics, ok, error = {}, False, f"{type(err).__name__}: {err}"
    except Exception as err:  # noqa: BLE001 - one broken task must not lose the others
        metrics, ok, error = {}, False, f"unexpected {type(err).__name__}: {err}"
    seconds = round(time.monotonic() - started, 1)
    tokens = sum(e.output_tokens for e in ledger.entries[before:])
    rate = round(tokens / seconds, 1) if seconds else 0.0
    return TaskResult(task, ok, seconds, tokens, rate, metrics, error)


def run_cv_import(
    gateway: Gateway, source: Path, out: Path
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


def run_scoring(gateway: Gateway, cv: str, out: Path) -> dict[str, object]:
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
    task: str, gateway: Gateway, cv: str, source_text: str, out: Path, model: str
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
    gateway: Gateway,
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
        return _timed(task, ledger, lambda: run_cv_import(gateway, source, out)[0])
    cv = extract_text(source)
    if task == "scoring":
        return _timed(task, ledger, lambda: run_scoring(gateway, cv, out))
    return _timed(task, ledger, lambda: run_letter(task, gateway, cv, cv, out, label))


def bench_model(
    spec: str, tasks: Sequence[str], source: Path, out: Path, *, skip_load: bool
) -> ModelReport:
    """Load the model named by ``spec`` and run the requested tasks under the heat monitor."""
    model, effort = split_spec(spec)
    out.mkdir(parents=True, exist_ok=True)
    ledger = _Ledger()
    gateway = _gateway(model, effort, ledger)
    results: list[TaskResult] = []
    with _loaded(model, skip_load=skip_load), HeatMonitor() as monitor:
        for task in tasks:
            if monitor.too_hot.is_set():
                break
            _say(f"  [{spec}] {task} ...")
            result = _run_task(task, gateway, ledger, source, out, spec)
            results.append(result)
            _say(f"  [{spec}] {task}: {_brief(result)}")
        heat = monitor.stats()
    gateway.close()
    return ModelReport(spec, results, heat, monitor.too_hot.is_set())


def _brief(result: TaskResult) -> str:
    if not result.ok:
        return f"FAILED after {result.seconds}s ({result.error})"
    return f"ok in {result.seconds}s, {result.tokens_per_s} tok/s, {result.metrics}"


def _markdown(reports: Sequence[ModelReport]) -> str:
    lines = [
        "# Model bench",
        "",
        "| Model | Task | OK | Time (s) | tok/s | Metrics |",
        "|---|---|---|---|---|---|",
    ]
    for report in reports:
        for r in report.results:
            detail = r.error if r.error else json.dumps(r.metrics, ensure_ascii=False)
            lines.append(
                f"| {report.model} | {r.task} | {'yes' if r.ok else 'NO'} | {r.seconds} "
                f"| {r.tokens_per_s} | {detail} |"
            )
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
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS))
    parser.add_argument("--tasks", nargs="+", choices=TASKS, default=list(TASKS))
    parser.add_argument("--cooldown", type=int, default=90, help="seconds between models")
    parser.add_argument(
        "--skip-load", action="store_true", help="use the model already loaded in LM Studio"
    )
    args = parser.parse_args(argv)

    data_dir = _data_dir()
    source = _find_cv(data_dir)
    run_dir = data_dir / "bench" / datetime.now().strftime("%Y%m%d-%H%M%S")
    log = io.StringIO()
    reports: list[ModelReport] = []
    for index, model in enumerate(args.models):
        if index:
            _say(f"cooling down {args.cooldown}s ...")
            time.sleep(args.cooldown)
        _say(f"== {model}")
        slug = model.replace("/", "__").replace("@", "--")
        try:
            with contextlib.redirect_stdout(log):  # the gateway's audit lines stay out of the way
                report = bench_model(
                    model, args.tasks, source, run_dir / slug, skip_load=args.skip_load
                )
        except subprocess.CalledProcessError as err:
            _say(f"  skipped: `lms {' '.join(err.cmd[1:])}` failed (exit {err.returncode})")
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
