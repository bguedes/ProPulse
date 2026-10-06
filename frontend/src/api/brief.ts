/**
 * The Application Brief (story 3.9): `GET /api/offers/{ref}/brief` answers a `BriefView`, one
 * read of everything the Brief shows, built by the server from its store alone (no model call,
 * no network). Each model-produced part carries its `ModelMarker`, or `null` when the ledger
 * holds no row for it.
 *
 * Every type comes from `schema.ts`; the answer is checked part by part before it is used, and a
 * closed value this client does not know (a band, a locality, a language) makes it unreadable.
 */
import { isAnswerView, isViolation } from "./answers";
import { isBriefApplication } from "./application";
import { type Fetcher, isRecord, readInit, requestData, unreadable } from "./http";
import { isOfferJob, isSummary } from "./jobs";
import { isAtsTarget, isFormReadability } from "./offers";
import { isPackageVersion } from "./package";
import { isPrefillOutcome, isPrefillReadiness, isPrefillReview, isPrefillStep } from "./prefill";
import type { components, paths } from "./schema";
import { isSentQuestion } from "./sentQuestion";

type Schemas = components["schemas"];

export type BriefView = Schemas["BriefView"];
export type BriefScore = Schemas["BriefScore"];
export type BriefCv = Schemas["BriefCv"];
export type BriefRejection = Schemas["BriefRejection"];
export type BriefAnswers = Schemas["BriefAnswers"];
export type BriefJob = Schemas["BriefJob"];
export type ModelMarker = Schemas["ModelMarker"];
export type CvDocument = Schemas["CvDocument"];
export type Locality = Schemas["Locality"];
export type AdaptationSource = Schemas["AdaptationSource"];

const BRIEF_PATH = "/api/offers/{ref}/brief" satisfies keyof paths;

/** Every closed value the Brief carries, exhaustively: a value added to the schema fails the type-check. */
const LOCALITY_SET = { local: true, hosted: true } as const satisfies Record<Locality, true>;
const SOURCE_SET = { baseline: true, ensemble: true } as const satisfies Record<AdaptationSource, true>;
const LANGUAGE_SET = { en: true, fr: true } as const satisfies Record<
  Schemas["TargetLanguage"],
  true
>;
const BAND_SET = { high: true, mid: true, low: true } as const satisfies Record<
  Schemas["ScoreBand"],
  true
>;
const HYDRATION_SET = {
  snippet_only: true,
  driven: true,
  pasted: true,
} as const satisfies Record<Schemas["Hydration"], true>;

export function briefPath(ref: number): string {
  return BRIEF_PATH.replace("{ref}", String(ref));
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function absent(value: unknown): boolean {
  return value === undefined || value === null;
}

function optional(value: unknown, check: (present: unknown) => boolean): boolean {
  return absent(value) || check(value);
}

function isString(value: unknown): boolean {
  return typeof value === "string";
}

function isStringList(value: unknown): boolean {
  return Array.isArray(value) && value.every(isString);
}

function isCount(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 0;
}

/** A list field the server may leave out (its default is empty). */
function listOf(value: unknown, check: (item: unknown) => boolean): boolean {
  return value === undefined || (Array.isArray(value) && value.every(check));
}

export function isModelMarker(value: unknown): value is ModelMarker {
  return (
    isRecord(value) &&
    typeof value["provider"] === "string" &&
    typeof value["model"] === "string" &&
    member(LOCALITY_SET, value["locality"])
  );
}

/** A number within `[low, high]`. */
function within(value: unknown, low: number, high: number): boolean {
  return typeof value === "number" && value >= low && value <= high;
}

/** A timestamp the browser can read. */
function isDateTime(value: unknown): boolean {
  return typeof value === "string" && !Number.isNaN(Date.parse(value));
}

function isScore(value: unknown): boolean {
  return (
    isRecord(value) &&
    within(value["score"], 0, 100) &&
    member(BAND_SET, value["band"]) &&
    typeof value["rationale"] === "string" &&
    isStringList(value["matched"]) &&
    isStringList(value["missed"]) &&
    member(LANGUAGE_SET, value["target_language"]) &&
    optional(value["marker"], isModelMarker)
  );
}

function isExperience(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["employer"] === "string" &&
    typeof value["role"] === "string" &&
    optional(value["period_text"], isString) &&
    listOf(value["technologies"], isString) &&
    listOf(value["bullets"], isString)
  );
}

function isCredential(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["title"] === "string" &&
    optional(value["issuer"], isString) &&
    optional(value["period_text"], isString)
  );
}

function isLanguage(value: unknown): boolean {
  return isRecord(value) && typeof value["name"] === "string" && optional(value["level"], isString);
}

function isHeader(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["name"] === "string" &&
    optional(value["headline"], isString) &&
    optional(value["location_text"], isString) &&
    listOf(value["contacts"], isString)
  );
}

export function isCvDocument(value: unknown): value is CvDocument {
  return (
    isRecord(value) &&
    isHeader(value["header"]) &&
    listOf(value["summary"], isString) &&
    listOf(value["experience"], isExperience) &&
    listOf(value["education"], isCredential) &&
    listOf(value["certifications"], isCredential) &&
    listOf(value["languages"], isLanguage)
  );
}

function isRegularity(value: unknown): boolean {
  return (
    isRecord(value) &&
    isCount(value["checks"]) &&
    isCount(value["passed"]) &&
    (value["passed"] as number) <= (value["checks"] as number) &&
    within(value["score"], 0, 1) &&
    listOf(value["failed"], isString)
  );
}

function isCv(value: unknown): boolean {
  return (
    isRecord(value) &&
    isCvDocument(value["cv_document"]) &&
    member(LANGUAGE_SET, value["target_language"]) &&
    isDateTime(value["created_at"]) &&
    listOf(value["tone_violations"], isViolation) &&
    listOf(value["missing_keywords"], isString) &&
    isRegularity(value["section_regularity"]) &&
    optional(value["marker"], isModelMarker) &&
    typeof value["package_url"] === "string" &&
    optional(value["package_version"], isPackageVersion) &&
    (value["source"] === undefined || member(SOURCE_SET, value["source"])) &&
    optional(value["ensemble_fallback"], isString) &&
    choiceFlags(value)
  );
}

/** Bruno's two choice flags (story 4.5): booleans, set only on an Ensemble CV, never both. */
function choiceFlags(value: Record<string, unknown>): boolean {
  const overridden = value["overridden"] ?? false;
  const unjudged = value["unjudged"] ?? false;
  if (typeof overridden !== "boolean" || typeof unjudged !== "boolean") return false;
  if (overridden && unjudged) return false;
  return !(overridden || unjudged) || value["source"] === "ensemble";
}

function isRejection(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["claims_failed"] === "boolean" &&
    optional(value["detected_language"], (present) => member(LANGUAGE_SET, present)) &&
    isCount(value["findings"]) &&
    isCount(value["drops"]) &&
    typeof value["package_url"] === "string"
  );
}

function isAnswers(value: unknown): boolean {
  return (
    isRecord(value) &&
    listOf(value["views"], isAnswerView) &&
    optional(value["marker"], isModelMarker)
  );
}

function isJob(value: unknown): boolean {
  return isOfferJob(value) && optional((value as Record<string, unknown>)["summary"], isSummary);
}

export function isBriefView(value: unknown): value is BriefView {
  return (
    isRecord(value) &&
    Number.isInteger(value["display_no"]) &&
    typeof value["title"] === "string" &&
    typeof value["company"] === "string" &&
    optional(value["location"], isString) &&
    member(HYDRATION_SET, value["hydration"]) &&
    optional(value["apply_url"], isString) &&
    optional(value["score"], isScore) &&
    optional(value["cv"], isCv) &&
    optional(value["rejection"], isRejection) &&
    optional(value["answers"], isAnswers) &&
    isAtsTarget(value["field_list"]) &&
    isFormReadability(value["form_readability"]) &&
    optional(value["job"], isJob) &&
    (value["complete"] === undefined || typeof value["complete"] === "boolean") &&
    optional(value["application"], isBriefApplication) &&
    optional(value["prefill_readiness"], isPrefillReadiness) &&
    optional(value["latest_prefill"], isPrefillOutcome) &&
    optional(value["prefill_step"], isPrefillStep) &&
    optional(value["prefill_review"], isPrefillReview) &&
    optional(value["prefill_drafting_failed"], (flag) => typeof flag === "boolean") &&
    optional(value["sent_question"], isSentQuestion) &&
    (value["answers_stale"] === undefined || typeof value["answers_stale"] === "boolean")
  );
}

/** The Brief of Offer `ref`, read once and checked: another Offer's Brief is unreadable. */
export async function readBrief(ref: number, fetcher: Fetcher = fetch): Promise<BriefView> {
  const data = await requestData(fetcher, briefPath(ref), readInit());
  if (!isBriefView(data) || data.display_no !== ref) throw unreadable();
  return data;
}
