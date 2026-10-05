/**
 * The pre-fill on Bruno's request (story 6.5): `POST /api/offers/{ref}/form/prefill`.
 *
 * In one server operation the package is frozen (or its latest version reused), a visible
 * browser window opens on the apply URL, the frozen values are typed into the controls the read
 * recorded, and the window is handed over: nothing is ever sent by the app. The answer is the
 * `PrefillOutcome`: where each value went and what was left empty, and why, never a value. A
 * status other than `ok` is still an answer; a refusal (`form_not_readable`, `form_not_read`,
 * `form_changed`, or a Copy Package code) is an `ApiRequestError`. Every type comes from
 * `schema.ts`; nothing here derives whether the action may run: the server's
 * `prefill_readiness` says so.
 */
import { bannerMatches, DRIVER_STATUS_SET, isBannerOrNone, isCountOrNone, isRemedyOrNone, retrySafe } from "./formRead";
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type PrefillOutcome = Schemas["PrefillOutcome"];
export type PrefillReadiness = Schemas["PrefillReadiness"];
export type PlanSkip = Schemas["PlanSkip"];
export type DeclineReason = Schemas["DeclineReason"];

const PREFILL_PATH = "/api/offers/{ref}/form/prefill" satisfies keyof paths;
const ACKNOWLEDGE_PATH = "/api/offers/{ref}/form/prefill/acknowledge" satisfies keyof paths;

/**
 * The server's bound on one pre-fill, in seconds: the freeze's bound, the driver client's timeout
 * and a margin (`propulse.domain.prefill.PREFILL_BOUND_SECONDS`; a backend test keeps them equal).
 */
export const PREFILL_SERVER_BOUND_S = 250;
/** How long the app waits: above the server's bound, so the server always answers first. */
export const PREFILL_TIMEOUT_MS = (PREFILL_SERVER_BOUND_S + 20) * 1000;

/** Every closed value, exhaustively: a value added to the schema fails the type-check. */
export const READINESS_SET = {
  ready: true,
  already_submitted: true,
  check_employer_site: true,
  form_not_readable: true,
  form_not_read: true,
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

export function prefillPath(ref: number): string {
  return PREFILL_PATH.replace("{ref}", String(ref));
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

/** Say Bruno checked the employer's site after a `page_acted` pre-fill; whether it was recorded. */
export async function acknowledgeSiteCheck(ref: number, fetcher: Fetcher = fetch): Promise<boolean> {
  const data = await requestData(fetcher, acknowledgePath(ref), writeInit("POST"));
  if (!isRecord(data) || typeof data["acknowledged"] !== "boolean") throw unreadable();
  return data["acknowledged"];
}

/** Pre-fill Offer `ref`'s form: freeze, type the frozen values, hand the window over. */
export async function prefillForm(ref: number, fetcher: Fetcher = fetch): Promise<PrefillOutcome> {
  const data = await requestData(fetcher, prefillPath(ref), writeInit("POST"), PREFILL_TIMEOUT_MS);
  if (!isPrefillOutcome(data)) throw unreadable();
  return data;
}

export interface PrefillApi {
  prefill: (ref: number) => Promise<PrefillOutcome>;
  /** Record the site check after a `page_acted` pre-fill (story 6.6). */
  acknowledge?: (ref: number) => Promise<boolean>;
}

/** The API over `fetcher`: the only request the pre-fill action sends. */
export function prefillApi(fetcher: Fetcher): PrefillApi {
  return {
    prefill: (ref) => prefillForm(ref, fetcher),
    acknowledge: (ref) => acknowledgeSiteCheck(ref, fetcher),
  };
}

export const SERVER_PREFILL: PrefillApi = prefillApi((input, init) => fetch(input, init));
