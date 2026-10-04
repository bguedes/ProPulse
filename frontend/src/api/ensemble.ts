/**
 * The Ensemble's latest stored run (story 4.4): `GET /api/offers/{ref}/ensemble/latest` answers
 * an `EnsembleRunView`, read back from the store as written (story 4.3a), never recomputed. It
 * carries the run's status and reason, the Judge's winner, rationale and the order it saw the
 * survivors in, each survivor's scores and one-line verdict, each discarded candidate's gates
 * and each dropped node's reason; never a word of the CV. Before the first run the server answers
 * `ensemble_not_run` (404).
 *
 * Every type comes from `schema.ts`; the answer is checked before it is used, and a closed value
 * this client does not know (a status, an adapter, a gate) makes it unreadable. The call is
 * injectable (`EnsembleApi`), so a test stubs it.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type EnsembleRunView = Schemas["EnsembleRunView"];
export type CandidateView = Schemas["CandidateView"];
export type DiscardedView = Schemas["DiscardedView"];
export type DroppedView = Schemas["DroppedView"];
export type GateFailure = Schemas["GateFailure"];
export type EnsembleAdapter = Schemas["EnsembleAdapter"];
export type RunStatus = Schemas["RunStatus"];
export type DiscardGate = Schemas["DiscardGate"];

/** The error code of an Offer the Ensemble has not run on yet. */
export const ENSEMBLE_NOT_RUN = "ensemble_not_run";

const LATEST_PATH = "/api/offers/{ref}/ensemble/latest" satisfies keyof paths;

/** The three adapters, in the fixed order every run is shown in. */
export const ADAPTER_ORDER = ["ats", "recruiter", "balanced"] as const satisfies readonly EnsembleAdapter[];

/** Every closed value the run carries, exhaustively: a value added to the schema fails the type-check. */
const ADAPTER_SET = { ats: true, recruiter: true, balanced: true } as const satisfies Record<EnsembleAdapter, true>;
const STATUS_SET = {
  ok: true,
  degraded: true,
  no_survivor: true,
  judge_unavailable: true,
} as const satisfies Record<RunStatus, true>;
const GATE_SET = {
  claims: true,
  language: true,
  tone: true,
  timeout: true,
  error: true,
} as const satisfies Record<DiscardGate, true>;
const ROLE_SET = {
  SCORER: true,
  CV_ADAPTER: true,
  CLAIM_EXTRACTOR: true,
  ENSEMBLE_ATS: true,
  ENSEMBLE_RECRUITER: true,
  ENSEMBLE_BALANCED: true,
  JUDGE: true,
  ANSWER_DRAFTER: true,
  CV_IMPORTER: true,
} as const satisfies Record<Schemas["LlmRole"], true>;

export function latestEnsemblePath(ref: number): string {
  return LATEST_PATH.replace("{ref}", String(ref));
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function absent(value: unknown): boolean {
  return value === undefined || value === null;
}

function optionalText(value: unknown): boolean {
  return absent(value) || typeof value === "string";
}

function isCount(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 0;
}

/** A score from 0 to 100. */
function isScore(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 0 && (value as number) <= 100;
}

function optionalScore(value: unknown): boolean {
  return absent(value) || isScore(value);
}

/** A list field the server may leave out (its default is empty). */
function listOf(value: unknown, check: (item: unknown) => boolean): boolean {
  return value === undefined || (Array.isArray(value) && value.every(check));
}

function isText(value: unknown): boolean {
  return typeof value === "string";
}

/** What every candidate carries: its adapter, role and node duration. */
function isNode(value: Record<string, unknown>): boolean {
  return member(ADAPTER_SET, value["adapter"]) && member(ROLE_SET, value["role"]) && isCount(value["duration_ms"]);
}

export function isGateFailure(value: unknown): value is GateFailure {
  return (
    isRecord(value) &&
    member(GATE_SET, value["gate"]) &&
    Array.isArray(value["codes"]) &&
    value["codes"].every(isText)
  );
}

export function isCandidateView(value: unknown): value is CandidateView {
  return (
    isRecord(value) &&
    isNode(value) &&
    value["status"] === "kept" &&
    (value["gate_duration_ms"] === undefined || isCount(value["gate_duration_ms"])) &&
    Array.isArray(value["sections"]) &&
    value["sections"].every(isText) &&
    listOf(value["missing_keywords"], isText) &&
    optionalScore(value["keyword_recall"]) &&
    optionalScore(value["narrative_coherence"]) &&
    optionalScore(value["tone_alignment"]) &&
    isScore(value["section_header_regularity"]) &&
    (value["factual_preservation"] === undefined || value["factual_preservation"] === "enforced") &&
    optionalText(value["verdict"])
  );
}

export function isDiscardedView(value: unknown): value is DiscardedView {
  return (
    isRecord(value) &&
    isNode(value) &&
    value["status"] === "discarded" &&
    (value["gate_duration_ms"] === undefined || isCount(value["gate_duration_ms"])) &&
    Array.isArray(value["failures"]) &&
    value["failures"].length > 0 &&
    value["failures"].every(isGateFailure)
  );
}

export function isDroppedView(value: unknown): value is DroppedView {
  return isRecord(value) && isNode(value) && value["status"] === "dropped" && typeof value["reason"] === "string";
}

/** A timestamp the browser can read. */
function isDateTime(value: unknown): boolean {
  return typeof value === "string" && !Number.isNaN(Date.parse(value));
}

/** The statuses whose Judge picked a winner. */
const DECIDED: ReadonlySet<unknown> = new Set<RunStatus>(["ok", "degraded"]);

/**
 * A run that holds together: each adapter once across the lists, a winner exactly when the Judge
 * decided and always a survivor, a Judge failure only on `judge_unavailable`, and an order that
 * names survivors only.
 */
function coherent(run: EnsembleRunView): boolean {
  const survivors = run.survivors.map((view) => view.adapter);
  const adapters = [...survivors, ...(run.discarded ?? []).map((view) => view.adapter), ...run.dropped.map((view) => view.adapter)];
  const winner = run.winner ?? null;
  const decided = DECIDED.has(run.status);
  return (
    new Set(adapters).size === adapters.length &&
    (winner === null ? !decided : decided && survivors.includes(winner)) &&
    (absent(run.judge_failure) || run.status === "judge_unavailable") &&
    (run.judge_order ?? []).every((adapter) => survivors.includes(adapter))
  );
}

export function isEnsembleRunView(value: unknown): value is EnsembleRunView {
  return (
    isRecord(value) &&
    Number.isInteger(value["display_no"]) &&
    typeof value["run_id"] === "string" &&
    isDateTime(value["created_at"]) &&
    member(STATUS_SET, value["status"]) &&
    optionalText(value["reason"]) &&
    (absent(value["winner"]) || member(ADAPTER_SET, value["winner"])) &&
    optionalText(value["rationale"]) &&
    optionalText(value["judge_failure"]) &&
    listOf(value["judge_order"], (item) => member(ADAPTER_SET, item)) &&
    Array.isArray(value["survivors"]) &&
    value["survivors"].every(isCandidateView) &&
    listOf(value["discarded"], isDiscardedView) &&
    Array.isArray(value["dropped"]) &&
    value["dropped"].every(isDroppedView) &&
    coherent(value as EnsembleRunView)
  );
}

/** Read Offer `ref`'s latest stored run; `ensemble_not_run` before its first. */
export async function latestEnsemble(ref: number, fetcher: Fetcher = fetch): Promise<EnsembleRunView> {
  const data = await requestData(fetcher, latestEnsemblePath(ref), readInit());
  if (!isEnsembleRunView(data)) throw unreadable();
  return data;
}

export interface EnsembleApi {
  latest: (ref: number) => Promise<EnsembleRunView>;
}

/** The API over `fetcher`: the only request the deliberation overlay sends. */
export function ensembleApi(fetcher: Fetcher): EnsembleApi {
  return { latest: (ref) => latestEnsemble(ref, fetcher) };
}

export const SERVER_ENSEMBLE: EnsembleApi = ensembleApi((input, init) => fetch(input, init));
