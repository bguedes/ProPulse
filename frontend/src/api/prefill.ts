/**
 * One `Pré-remplir` press on Bruno's request (stories 6.5, 9.5): `POST /api/offers/{ref}/form/prefill`.
 *
 * In one server operation the form is read (a window opens and closes), then, when every open
 * question of the read has a current draft, the package is frozen (or its latest version
 * reused), a new window opens on the apply URL, the frozen values are typed into the controls
 * the read recorded, and the window is handed over: nothing is ever sent by the app. The answer
 * is the press: `filled` with the `PrefillOutcome` (where each value went and what was left
 * empty, never a value), `drafting` with the answers-only job drafting the new questions
 * (nothing filled), or `read_stopped` with the read that did not end `ok`. `step=fill` is
 * `Remplir le formulaire`: the fill against the latest read. A refusal (`form_not_readable`,
 * `form_changed`, or a Copy Package code) is an `ApiRequestError`. Every type comes from
 * `schema.ts`; nothing here derives whether the action may run or which button shows: the
 * server's `prefill_readiness` and `prefill_step` say so.
 */
import {
  bannerMatches,
  DRIVER_STATUS_SET,
  isBannerOrNone,
  isCountOrNone,
  isFormRead,
  isRemedyOrNone,
  retrySafe,
} from "./formRead";
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type PrefillOutcome = Schemas["PrefillOutcome"];
export type PrefillReadiness = Schemas["PrefillReadiness"];
export type PlanSkip = Schemas["PlanSkip"];
export type DeclineReason = Schemas["DeclineReason"];
export type PrefillPress = Schemas["PrefillPressView"];
export type PrefillStep = Schemas["PrefillStep"];
export type PressResult = Schemas["PressResult"];
export type PrefillReview = Schemas["PrefillReview"];

const PREFILL_PATH = "/api/offers/{ref}/form/prefill" satisfies keyof paths;
const ACKNOWLEDGE_PATH = "/api/offers/{ref}/form/prefill/acknowledge" satisfies keyof paths;

/**
 * The server's bound on one press, in seconds: the read's bound, then the freeze's, the driver
 * client's timeout and a margin, then the press's own margin for the read's storage and the
 * drafting start (`propulse.domain.prefill_press.PRESS_BOUND_SECONDS`; a backend test keeps
 * them equal).
 */
export const PREFILL_SERVER_BOUND_S = 450;
/** How long the app waits: above the server's bound, so the server always answers first. */
export const PREFILL_TIMEOUT_MS = (PREFILL_SERVER_BOUND_S + 20) * 1000;

/** Every closed value, exhaustively: a value added to the schema fails the type-check. */
export const READINESS_SET = {
  ready: true,
  already_submitted: true,
  check_employer_site: true,
  form_not_readable: true,
  not_adapted: true,
  generation_running: true,
} as const satisfies Record<PrefillReadiness, true>;

export const PLAN_SKIP_SET = {
  not_observed: true,
  not_mapped: true,
  no_value: true,
  over_budget: true,
  multiline_value: true,
  unlabelled: true,
  not_a_cv_file: true,
  kind_mismatch: true,
  file_type_not_accepted: true,
  file_changed: true,
  plan_full: true,
} as const satisfies Record<PlanSkip, true>;

export const DECLINE_REASON_SET = {
  missing: true,
  custom_widget: true,
  action_control: true,
  credential: true,
  not_fillable: true,
  not_plain_choice: true,
  page_script_attached: true,
  in_shadow_root: true,
  control_changed: true,
  invalid_value: true,
  fill_failed: true,
} as const satisfies Record<DeclineReason, true>;

export const STEP_SET = { read_then_fill: true, fill: true } as const satisfies Record<PrefillStep, true>;
const RESULT_SET = { filled: true, drafting: true, read_stopped: true } as const satisfies Record<PressResult, true>;

/** The press's path; `fill` (`Remplir le formulaire`) asks for the fill against the latest read. */
export function prefillPath(ref: number, step: PrefillStep = "read_then_fill"): string {
  const path = PREFILL_PATH.replace("{ref}", String(ref));
  return step === "fill" ? `${path}?step=fill` : path;
}

export function acknowledgePath(ref: number): string {
  return ACKNOWLEDGE_PATH.replace("{ref}", String(ref));
}

function listLength(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

/** The server's empty count is the three empty lists together, when it is given. */
function countMatches(value: Record<string, unknown>): boolean {
  const count = value["empty_count"];
  if (count === undefined) return true;
  return count === listLength(value["declined"]) + listLength(value["skipped"]) + listLength(value["not_attempted"]);
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function listOf(value: unknown, check: (item: unknown) => boolean): boolean {
  return value === undefined || (Array.isArray(value) && value.every(check));
}

function isLabelled(value: unknown): value is Record<string, unknown> {
  return isRecord(value) && typeof value["label"] === "string";
}

function isFilled(value: unknown): boolean {
  return isLabelled(value) && typeof value["reference"] === "string";
}

function isDeclined(value: unknown): boolean {
  return isFilled(value) && member(DECLINE_REASON_SET, (value as Record<string, unknown>)["reason"]);
}

function isSkipped(value: unknown): boolean {
  return (
    isLabelled(value) &&
    (value["reference"] === undefined || value["reference"] === null || typeof value["reference"] === "string") &&
    member(PLAN_SKIP_SET, value["reason"])
  );
}

export function isPrefillReadiness(value: unknown): value is PrefillReadiness {
  return member(READINESS_SET, value);
}

export function isPrefillOutcome(value: unknown): value is PrefillOutcome {
  return (
    isRecord(value) &&
    typeof value["application_id"] === "string" &&
    Number.isInteger(value["package_version"]) &&
    (value["package_version"] as number) >= 1 &&
    (value["status"] === undefined || value["status"] === null || member(DRIVER_STATUS_SET, value["status"])) &&
    listOf(value["filled"], isFilled) &&
    listOf(value["declined"], isDeclined) &&
    listOf(value["skipped"], isSkipped) &&
    listOf(value["not_attempted"], isFilled) &&
    listOf(value["submit_controls"], isLabelled) &&
    (value["handed_over"] === undefined || typeof value["handed_over"] === "boolean") &&
    // A window is handed over only after an `ok` fill.
    (value["handed_over"] !== true || value["status"] === "ok") &&
    typeof value["at"] === "string" &&
    isBannerOrNone(value["banner"]) &&
    bannerMatches(value["status"] ?? "ok", value["banner"]) &&
    isRemedyOrNone(value["remedy_code"]) &&
    isCountOrNone(value["empty_count"]) &&
    countMatches(value) &&
    retrySafe(value["status"], value["banner"])
  );
}

export function isPrefillStep(value: unknown): value is PrefillStep {
  return member(STEP_SET, value);
}

/** The review the server names after a drafting stop: the drafted questions' labels. */
export function isPrefillReview(value: unknown): value is PrefillReview {
  return (
    isRecord(value) &&
    Array.isArray(value["drafted"]) &&
    value["drafted"].length > 0 &&
    value["drafted"].every((label) => typeof label === "string")
  );
}

/** A press carries exactly what its result names (the server's own rule, checked again). */
export function isPrefillPress(value: unknown): value is PrefillPress {
  if (!isRecord(value) || !member(STEP_SET, value["step"]) || !member(RESULT_SET, value["result"])) return false;
  const read = value["read"] ?? null;
  const prefill = value["prefill"] ?? null;
  const job = value["job_id"] ?? null;
  const filled = value["result"] === "filled";
  return (
    (read === null || isFormRead(read)) &&
    (prefill === null || isPrefillOutcome(prefill)) &&
    (job === null || typeof job === "string") &&
    filled === (prefill !== null) &&
    (value["result"] === "drafting") === (job !== null) &&
    (value["result"] !== "read_stopped" || read !== null)
  );
}

/** Say Bruno checked the employer's site after a `page_acted` pre-fill; whether it was recorded. */
export async function acknowledgeSiteCheck(ref: number, fetcher: Fetcher = fetch): Promise<boolean> {
  const data = await requestData(fetcher, acknowledgePath(ref), writeInit("POST"));
  if (!isRecord(data) || typeof data["acknowledged"] !== "boolean") throw unreadable();
  return data["acknowledged"];
}

/** Press for Offer `ref`: read the form, then fill it (or stop for drafting); `fill` skips the read. */
export async function prefillForm(
  ref: number,
  step: PrefillStep = "read_then_fill",
  fetcher: Fetcher = fetch,
): Promise<PrefillPress> {
  const data = await requestData(fetcher, prefillPath(ref, step), writeInit("POST"), PREFILL_TIMEOUT_MS);
  if (!isPrefillPress(data)) throw unreadable();
  return data;
}

export interface PrefillApi {
  prefill: (ref: number, step: PrefillStep) => Promise<PrefillPress>;
  /** Record the site check after a `page_acted` pre-fill (story 6.6). */
  acknowledge?: (ref: number) => Promise<boolean>;
}

/** The API over `fetcher`: the only request the pre-fill action sends. */
export function prefillApi(fetcher: Fetcher): PrefillApi {
  return {
    prefill: (ref, step) => prefillForm(ref, step, fetcher),
    acknowledge: (ref) => acknowledgeSiteCheck(ref, fetcher),
  };
}

export const SERVER_PREFILL: PrefillApi = prefillApi((input, init) => fetch(input, init));
