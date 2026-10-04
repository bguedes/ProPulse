/**
 * The deliberation overlay's copy (story 4.4), verbatim. Direct, senior register: the app
 * reports what the Judge decided and why; it never celebrates the pick.
 */
import type { DiscardGate, EnsembleAdapter, GateFailure, RunStatus } from "../api/ensemble";
import { formatEur } from "./cost";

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

// ------------------------------------------------------------------ the override (story 4.5)
/** The Judge's original card, once Bruno chose another. */
export const JUDGE_PICK_LABEL = "Judge's pick";
/** The card Bruno chose over the Judge's pick. */
export const YOUR_CHOICE_LABEL = "Your choice";

/** The accessible name of a kept card that is not the Judge's pick: `Choose recruiter instead of the Judge's pick`. */
export function chooseInstead(adapter: EnsembleAdapter): string {
  return `Choose ${ADAPTER_SHORT[adapter]} instead of the Judge's pick`;
}

/** The accessible name of the Judge's own card, to go back to it: `Choose ATS, the Judge's pick`. */
export function chooseJudgePick(adapter: EnsembleAdapter): string {
  return `Choose ${ADAPTER_SHORT[adapter]}, the Judge's pick`;
}

/** The accessible name of a kept card when the Judge gave no pick: `Choose balanced`. */
export function chooseCandidate(adapter: EnsembleAdapter): string {
  return `Choose ${ADAPTER_SHORT[adapter]}`;
}

/** The card footer's visible button label; its accessible name says which and over what. */
export const CHOOSE_LABEL = "Choose";

/** The action of the banner over a choice not recorded: the run is read again. */
export const READ_RUN_AGAIN = "Read the run again";

/** Why a choice was refused when the Offer, its Score or the CV changed since the run shown. */
export function inputsChanged(displayNo: number): string {
  return `the Offer, its Score or the CV changed since this run: re-run the Ensemble with ${ensembleCommand(displayNo)}`;
}

/**
 * A refused or failed override; nothing was recorded.
 * @errorBanner
 */
export function overrideNotRecorded(reason: string): string {
  return `Choice not recorded: ${reason}`;
}

/** An adapter's short name, as the override's toast and names say it: `ATS`, `recruiter`, `balanced`. */
export function adapterShort(adapter: EnsembleAdapter): string {
  return ADAPTER_SHORT[adapter];
}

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

// ------------------------------------------------------------------ the re-run (story 4.6)
/** The re-run control's visible label; its accessible name adds the estimate. */
export const RERUN_LABEL = "Re-run Ensemble";

/**
 * What the re-run control's name needs of the estimate: the projection (an upper bound), what is
 * left of the cap, whether every model chain is local, and whether the projection breaches the cap.
 */
export interface RerunCost {
  projectedMicroEur: number;
  remainingMicroEur: number;
  local: boolean;
  breachesCap: boolean;
}

/**
 * The re-run control's accessible name: `Re-run Ensemble, estimated free (local models)` only
 * when every model chain is local; `Re-run Ensemble, up to €0.04 of €8.20 left this month`;
 * `Re-run Ensemble, up to €0.90, over the €0.50 left this month` when it would breach the cap;
 * without an estimate, `Re-run Ensemble, cost estimate unavailable`; `pending` while it is read.
 */
export function rerunName(cost: RerunCost | null, pending = false): string {
  if (pending) return `${RERUN_LABEL}, estimating the cost`;
  if (cost === null) return `${RERUN_LABEL}, cost estimate unavailable`;
  if (cost.local) return `${RERUN_LABEL}, estimated free (local models)`;
  const projected = formatEur(cost.projectedMicroEur);
  const remaining = formatEur(cost.remainingMicroEur);
  if (cost.breachesCap) return `${RERUN_LABEL}, up to ${projected}, over the ${remaining} left this month`;
  return `${RERUN_LABEL}, up to ${projected} of ${remaining} left this month`;
}

/** The generating state's live line. */
export const RERUNNING = "Re-running the Ensemble… this can take several minutes.";

/**
 * A re-run that did not happen or failed; the previous run stays on screen.
 * @errorBanner
 */
export function rerunFailed(reason: string): string {
  return `Ensemble not re-run: ${reason}`;
}

/**
 * A re-run whose answer never came (a timeout, the app unreachable), after the latest stored run
 * was read again and is still the one shown.
 * @errorBanner
 */
export function rerunUnconfirmed(reason: string): string {
  return `Ensemble re-run not confirmed: ${reason}. The run shown is the latest stored.`;
}
