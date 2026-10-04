/**
 * The Ensemble's latest stored run (story 4.4): `GET /api/offers/{ref}/ensemble/latest` answers
 * an `EnsembleRunView`, read back from the store as written (story 4.3a), never recomputed. It
 * carries the run's status and reason, the Judge's winner, rationale and the order it saw the
 * survivors in, each survivor's scores and one-line verdict, each discarded candidate's gates
 * and each dropped node's reason; never a word of the CV. Before the first run the server answers
 * `ensemble_not_run` (404).
 *
 * Story 4.5: every run also carries `judge_winner` (the Judge's pick, never changed) and `chosen`
 * (Bruno's live choice, or null). `POST /api/offers/{ref}/ensemble/override` with `{run_id,
 * adapter}` records his choice of a kept candidate and answers the run with `chosen` set; a run
 * that is no longer the latest is refused `override_stale` (409), one whose inputs changed
 * `override_inputs_changed` (409, re-run the Ensemble), an Application already marked submitted
 * `application_submitted` (409), a candidate the run did not keep `not_selectable` (422).
 *
 * Story 4.6: `GET /api/offers/{ref}/ensemble/estimate` answers one run's projected cost against
 * the month (`EnsembleEstimateView`, money in integer micro-euros; 0 on local models), and
 * `POST /api/offers/{ref}/ensemble` with `{force: true}` re-runs the Ensemble alone and answers
 * the new run. A run already in progress is refused `ensemble_busy` (409); a projection over the
 * cap `cost_cap_exceeded` (503), which the shared HTTP layer announces to the cost cap modal.
 *
 * Every type comes from `schema.ts`; the answer is checked before it is used, and a closed value
 * this client does not know (a status, an adapter, a gate) makes it unreadable. The call is
 * injectable (`EnsembleApi`), so a test stubs it.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable, writeInit } from "./http";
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
export type EnsembleEstimateView = Schemas["EnsembleEstimateView"];

/** The error code of an Offer the Ensemble has not run on yet. */
export const ENSEMBLE_NOT_RUN = "ensemble_not_run";

const LATEST_PATH = "/api/offers/{ref}/ensemble/latest" satisfies keyof paths;
const OVERRIDE_PATH = "/api/offers/{ref}/ensemble/override" satisfies keyof paths;
const ENSEMBLE_PATH = "/api/offers/{ref}/ensemble" satisfies keyof paths;
const ESTIMATE_PATH = "/api/offers/{ref}/ensemble/estimate" satisfies keyof paths;

/** The error code of a run refused because one is already in progress on the Offer. */
export const ENSEMBLE_BUSY = "ensemble_busy";

/** How long a re-run may take before the page stops waiting: three adapters, three gates, the Judge. */
export const RERUN_TIMEOUT_MS = 20 * 60_000;

/** The body of an override: the run Bruno was shown and the kept candidate he chose. */
export type OverrideBody = NonNullable<
  paths["/api/offers/{ref}/ensemble/override"]["post"]["requestBody"]
>["content"]["application/json"];

/** The error codes of a refused override. */
export const OVERRIDE_STALE = "override_stale";
export const NOT_SELECTABLE = "not_selectable";
export const OVERRIDE_INPUTS_CHANGED = "override_inputs_changed";
export const APPLICATION_SUBMITTED = "application_submitted";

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

export function overrideEnsemblePath(ref: number): string {
  return OVERRIDE_PATH.replace("{ref}", String(ref));
}

export function ensemblePath(ref: number): string {
  return ENSEMBLE_PATH.replace("{ref}", String(ref));
}

export function estimateEnsemblePath(ref: number): string {
  return ESTIMATE_PATH.replace("{ref}", String(ref));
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
 * decided and always a survivor, a Judge failure only on `judge_unavailable`, an order that
 * names survivors only, a `judge_winner` that is the winner, and a choice that is a survivor.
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
    (run.judge_order ?? []).every((adapter) => survivors.includes(adapter)) &&
    (run.judge_winner === undefined || (run.judge_winner ?? null) === winner) &&
    (absent(run.chosen) || survivors.includes(run.chosen as EnsembleAdapter))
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
    (absent(value["judge_winner"]) || member(ADAPTER_SET, value["judge_winner"])) &&
    (absent(value["chosen"]) || member(ADAPTER_SET, value["chosen"])) &&
    coherent(value as EnsembleRunView)
  );
}

/** Read Offer `ref`'s latest stored run; `ensemble_not_run` before its first. */
export async function latestEnsemble(ref: number, fetcher: Fetcher = fetch): Promise<EnsembleRunView> {
  const data = await requestData(fetcher, latestEnsemblePath(ref), readInit());
  if (!isEnsembleRunView(data)) throw unreadable();
  return data;
}

/** Record Bruno's choice of `adapter` in the run `runId` of Offer `ref`; the run comes back with `chosen` set. */
export async function overrideEnsemble(
  ref: number,
  runId: string,
  adapter: EnsembleAdapter,
  fetcher: Fetcher = fetch,
): Promise<EnsembleRunView> {
  const body: OverrideBody = { run_id: runId, adapter };
  const data = await requestData(fetcher, overrideEnsemblePath(ref), writeInit("POST", body));
  if (!isEnsembleRunView(data) || data.run_id !== runId || (data.chosen ?? null) !== adapter) throw unreadable();
  return data;
}

/** An estimate that holds together: counts only, `remaining` within the cap. */
export function isEnsembleEstimateView(value: unknown): value is EnsembleEstimateView {
  return (
    isRecord(value) &&
    Number.isInteger(value["display_no"]) &&
    isCount(value["projected_micro_eur"]) &&
    isCount(value["spent_micro_eur"]) &&
    isCount(value["cap_micro_eur"]) &&
    isCount(value["remaining_micro_eur"]) &&
    (value["remaining_micro_eur"] as number) <= (value["cap_micro_eur"] as number) &&
    typeof value["breaches_cap"] === "boolean" &&
    typeof value["local"] === "boolean"
  );
}

/** One Ensemble run's projected cost on Offer `ref` (and no other), against the month; no model is called. */
export async function estimateEnsemble(ref: number, fetcher: Fetcher = fetch): Promise<EnsembleEstimateView> {
  const data = await requestData(fetcher, estimateEnsemblePath(ref), readInit());
  if (!isEnsembleEstimateView(data) || data.display_no !== ref) throw unreadable();
  return data;
}

/** Re-run the Ensemble alone on Offer `ref`; the new run comes back. It can take minutes. */
export async function rerunEnsemble(ref: number, fetcher: Fetcher = fetch): Promise<EnsembleRunView> {
  const data = await requestData(fetcher, ensemblePath(ref), writeInit("POST", { force: true }), RERUN_TIMEOUT_MS);
  if (!isEnsembleRunView(data)) throw unreadable();
  return data;
}

export interface EnsembleApi {
  latest: (ref: number) => Promise<EnsembleRunView>;
  /** Without it, the overlay shows the run read-only: no card can be chosen. */
  override?: (ref: number, runId: string, adapter: EnsembleAdapter) => Promise<EnsembleRunView>;
  /** Without it, the re-run control's name says the estimate is unavailable. */
  estimate?: (ref: number) => Promise<EnsembleEstimateView>;
  /** Without it, the overlay offers no re-run. */
  rerun?: (ref: number) => Promise<EnsembleRunView>;
}

/** The API over `fetcher`: the overlay's read, its override (story 4.5), its estimate and re-run (4.6). */
export function ensembleApi(fetcher: Fetcher): EnsembleApi {
  return {
    latest: (ref) => latestEnsemble(ref, fetcher),
    override: (ref, runId, adapter) => overrideEnsemble(ref, runId, adapter, fetcher),
    estimate: (ref) => estimateEnsemble(ref, fetcher),
    rerun: (ref) => rerunEnsemble(ref, fetcher),
  };
}

export const SERVER_ENSEMBLE: EnsembleApi = ensembleApi((input, init) => fetch(input, init));
