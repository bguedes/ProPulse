/**
 * The deliberation overlay's copy (story 4.4), verbatim. Direct, senior register: the app
 * reports what the Judge decided and why; it never celebrates the pick.
 */
import type { DiscardGate, EnsembleAdapter, GateFailure, RunStatus } from "../api/ensemble";

// ------------------------------------------------------------------ the opener
export const INSPECT_JUDGE = "Inspect Judge";
export const INSPECT_KEY = "E";

/** Why `Inspect Judge` is disabled: the Offer has no stored run yet; the command follows in mono. */
export const ENSEMBLE_NOT_RUN_LEAD = "Run the Ensemble on this Offer first:";

/** The companion command that runs the Ensemble on Offer `displayNo`. */
export function ensembleCommand(displayNo: number): string {
  return `uv run python -m companion offer ensemble ${displayNo}`;
}

// ------------------------------------------------------------------ the overlay
export const OVERLAY_TITLE = "Judge deliberation";
export const CLOSE_OVERLAY = "Close";
export const OVERLAY_LOADING = "Reading the latest Ensemble run.";
export const CANDIDATES_LABEL = "Candidates";

/**
 * A failed read of the latest run.
 * @errorBanner
 */
export function ensembleNotRead(reason: string): string {
  return `Ensemble run not read: ${reason}`;
}

const STATUS_NAMES: Record<RunStatus, string> = {
  ok: "ok",
  degraded: "degraded",
  no_survivor: "no survivor",
  judge_unavailable: "Judge unavailable",
};

/** The header's status line: `Run ok · 3 October`. */
export function runLine(status: RunStatus, day: string): string {
  return `Run ${STATUS_NAMES[status]} · ${day}`;
}

/** The header line of a run without a winner. */
export function noWinner(status: RunStatus, judgeFailure: string | null): string {
  if (status === "no_survivor") return "No winner: no candidate passed the gates.";
  const why = judgeFailure === null || judgeFailure === "" ? "" : ` (${judgeFailure})`;
  return `No winner: the Judge gave no decision${why}.`;
}

/** The Judge's one-line rationale. */
export function rationaleLine(rationale: string): string {
  return `Judge's rationale: ${rationale}`;
}

/** The order the Judge saw the survivors in: `Order shown to the Judge: recruiter, ATS, balanced`. */
export function judgeOrder(order: readonly EnsembleAdapter[]): string {
  return `Order shown to the Judge: ${order.map((adapter) => ADAPTER_SHORT[adapter]).join(", ")}`;
}

// ------------------------------------------------------------------ the cards
const ADAPTER_SHORT: Record<EnsembleAdapter, string> = {
  ats: "ATS",
  recruiter: "recruiter",
  balanced: "balanced",
};

const LETTERS: Record<EnsembleAdapter, string> = { ats: "A", recruiter: "B", balanced: "C" };

/** The card's mono badge: `Candidate A · ATS adapter`. */
export function candidateBadge(adapter: EnsembleAdapter): string {
  return `Candidate ${LETTERS[adapter]} · ${ADAPTER_SHORT[adapter]} adapter`;
}

/** The card's serif name. */
export const CANDIDATE_NAMES: Record<EnsembleAdapter, string> = {
  ats: "ATS signals",
  recruiter: "Human reader",
  balanced: "Pre-balanced",
};

/** The card's subtitle: what the adapter writes for. */
export const CANDIDATE_SUBTITLES: Record<EnsembleAdapter, string> = {
  ats: "Keywords and standard structure, for the ATS",
  recruiter: "Narrative and tone, for the recruiter",
  balanced: "Both audiences in one draft",
};

/** The winner's text label, so the outcome never rests on colour or position. */
export const WINNER_LABEL = "Winner, picked by the Judge";
export const SELECTED_STAMP = "SELECTED";

// ------------------------------------------------------------------ the scorelines
export const KEYWORD_RECALL = "Keyword recall";
export const SECTION_REGULARITY = "Section-header regularity";
export const NARRATIVE_COHERENCE = "Narrative coherence";
export const TONE_ALIGNMENT = "Tone alignment";
export const FACTUAL_PRESERVATION = "Factual preservation";
export const ENFORCED = "enforced";
export const NOT_SCORED_VALUE = "n/a";

/** A score's accessible value: `82 out of 100`. */
export function scoreValue(score: number): string {
  return `${score} out of 100`;
}

export const NOT_SCORED_TEXT = "not scored: the Judge gave no decision";
export const ENFORCED_TEXT = "enforced by the claim gate, never scored by the Judge";

export const VERDICT_LABEL = "Judge's verdict";
export const NO_VERDICT = "No verdict: the Judge gave no decision.";

// ------------------------------------------------------------------ the outcomes
/** `(a, b)` after a phrase, or nothing without detail. */
function detail(parts: readonly string[]): string {
  return parts.length === 0 ? "" : ` (${parts.join(", ")})`;
}

const GATE_PHRASES: Record<DiscardGate, (codes: readonly string[]) => string> = {
  claims: (codes) => `failed the claim check${detail(codes)}`,
  language: (codes) => `failed the language check${detail(codes)}`,
  tone: (codes) => `failed the tone check${detail(codes)}`,
  timeout: () => "its check timed out",
  error: (codes) => `its check could not run${detail(codes)}`,
};

/**
 * A discarded candidate's outcome, every gate with all its rule codes:
 * `Discarded: failed the claim check (fabricated:unsupported:ab12); failed the tone check (em_dash).`
 */
export function discardedBy(failures: readonly GateFailure[]): string {
  return `Discarded: ${failures.map((failure) => GATE_PHRASES[failure.gate](failure.codes)).join("; ")}.`;
}

/** The reason a dropped node carries when its model call outlived its budget. */
const TIMEOUT_REASON = "timeout";

/** A dropped node's outcome: `Dropped: the model call timed out.`, or failed, with the error's type. */
export function droppedFor(reason: string): string {
  if (reason === TIMEOUT_REASON) return "Dropped: the model call timed out.";
  return `Dropped: the model call failed${detail(reason === "" ? [] : [reason])}.`;
}

export const NOT_RECORDED = "Not recorded in this run.";
