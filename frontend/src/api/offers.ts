/**
 * The Offers: `GET /api/offers` (the default queue, slim rows), `GET /api/offers/{ref}` (one
 * Offer, its text included), `PUT /api/offers/{ref}/dream` and `POST /api/offers/{ref}/hydrate`
 * (story 3.2: the pasted full text, and the apply URL when given; no model, no fetch).
 *
 * Every type comes from `schema.ts`, generated from the app's OpenAPI schema; none is written
 * by hand. The band, the age and the aging flag are the server's (AD-17): nothing here
 * computes them. An answer is checked field by field before it is used: a closed value this
 * client does not know (a band, a hydration, a source) makes the answer unreadable, never a
 * blank label. Only the detail carries the expected field list (story 3.3), its values filled
 * by the server from the confirmed CV: nothing here derives a field or a value. The detail also
 * carries the Offer's latest generation job (story 3.7B), or `null` without one, and its drafted
 * answers merged with Bruno's edits (story 3.8), each checked like the rest.
 *
 * Story 8.4b: a snippet-only Offer whose posting was found on the employer's site reads
 * `fetched`, derived by the server on every read (never stored), and its detail carries the
 * found posting (`posting_match`). `POST /api/offers/{ref}/posting-match/confirm` and `.../reject`
 * name the read Bruno saw; nothing here fetches a posting.
 *
 * Story 9.3: an Offer whose clear match confirmed itself automatically is `driven` and flagged
 * `auto_confirmed`; its detail carries that posting (`auto_match`), and `.../reject` with its read
 * is `Ce n'est pas elle`.
 */
import {
  type Fetcher,
  isRecord,
  readInit,
  requestData,
  requestEnvelope,
  unreadable,
  writeInit,
} from "./http";
import { isAnswerList } from "./answers";
import { isOfferJob } from "./jobs";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type OfferSummary = Schemas["OfferSummary"];
export type OfferDetail = Schemas["OfferDTO"];
export type ScoreBand = Schemas["ScoreBand"];
/** The hydration the API answers: the stored one, or `fetched` (story 8.4b). */
export type Hydration = Schemas["HydrationView"];
export type PostingMatch = Schemas["PostingMatch"];
/** The posting confirmed automatically as a clear match (story 9.3). */
export type AutoMatch = Schemas["AutoMatch"];
/** The tag of an Offer an automatic job generated (story 9.4), derived by the server. */
export type AutoReview = Schemas["AutoReview"];
export type Paused = Schemas["Paused"];
export type PauseReason = Schemas["PauseReason"];
export type AtsTarget = Schemas["AtsTarget"];
export type AtsType = Schemas["AtsType"];
export type ExpectedField = Schemas["ExpectedField"];
export type FieldKind = Schemas["FieldKind"];
export type Confidence = Schemas["Confidence"];
export type ValueSlot = Schemas["ValueSlot"];
/** Whether the Offer's form may be read on request, else the closed reason (story 6.4). */
export type FormReadability = Schemas["FormReadability"];
export type UnreadableReason = Schemas["UnreadableReason"];
/** Whether `Generate package` may be pressed, else why not, as the server derives it (story 9.1). */
export type GenerationReadiness = Schemas["GenerationReadiness"];
export type ReadinessState = Schemas["ReadinessState"];
type DreamBody =
  paths["/api/offers/{ref}/dream"]["put"]["requestBody"]["content"]["application/json"];
type HydrateBody =
  paths["/api/offers/{ref}/hydrate"]["post"]["requestBody"]["content"]["application/json"];
type MatchBody =
  paths["/api/offers/{ref}/posting-match/confirm"]["post"]["requestBody"]["content"]["application/json"];

export const OFFERS_PATH = "/api/offers" satisfies keyof paths;
const OFFER_PATH = "/api/offers/{ref}" satisfies keyof paths;
const DREAM_PATH = "/api/offers/{ref}/dream" satisfies keyof paths;
const HYDRATE_PATH = "/api/offers/{ref}/hydrate" satisfies keyof paths;
const SCORE_PATH = "/api/offers/{ref}/score" satisfies keyof paths;
/** A score calls a model: it may take longer than a plain read. */
const SCORE_TIMEOUT_MS = 180_000;
const CONFIRM_MATCH_PATH = "/api/offers/{ref}/posting-match/confirm" satisfies keyof paths;
const REJECT_MATCH_PATH = "/api/offers/{ref}/posting-match/reject" satisfies keyof paths;

/** Every band and hydration, exhaustively: a value added to the schema fails the type-check. */
const BAND_SET = { high: true, mid: true, low: true } as const satisfies Record<ScoreBand, true>;
const AUTO_REVIEW_SET = {
  ready_to_review: true,
  ready_to_check: true,
  ready_unchecked_answers: true,
  no_version_kept: true,
  generation_failed: true,
} as const satisfies Record<AutoReview, true>;
const HYDRATION_SET = {
  snippet_only: true,
  fetched: true,
  driven: true,
  pasted: true,
} as const satisfies Record<Hydration, true>;
const PAUSE_REASON_SET = {
  cost_cap: true,
  max_failures: true,
  precondition: true,
} as const satisfies Record<PauseReason, true>;
/** Every ATS, field kind and confidence (story 3.3), exhaustively, as above. */
const ATS_SET = {
  greenhouse: true,
  lever: true,
  workday: true,
  smartrecruiters: true,
  ashby: true,
  personio: true,
  join: true,
  unknown: true,
} as const satisfies Record<AtsType, true>;
const FIELD_KIND_SET = {
  identity: true,
  contact: true,
  link: true,
  file: true,
  open_question: true,
  choice: true,
  fact: true,
} as const satisfies Record<FieldKind, true>;
const CONFIDENCE_SET = {
  anticipated: true,
  observed: true,
} as const satisfies Record<Confidence, true>;
const SLOT_SET = {
  first_name: true,
  last_name: true,
  full_name: true,
  email: true,
  phone: true,
  linkedin: true,
  cv_file: true,
} as const satisfies Record<ValueSlot, true>;
const UNREADABLE_SET = {
  no_apply_url: true,
  job_board: true,
  not_allowlisted: true,
} as const satisfies Record<UnreadableReason, true>;
const READINESS_SET = {
  ready: true,
  scoring: true,
  scoring_failed: true,
  score_parked: true,
  not_hydrated: true,
  needs_posting: true,
  hidden: true,
  no_cv: true,
} as const satisfies Record<ReadinessState, true>;
/** A calendar date as the server sends it: `YYYY-MM-DD`. */
const ISO_DATE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
/**
 * The sources the server writes (`propulse/domain/offers.py`: `linkedin`, `manual`). The schema
 * types `source` as a string; the screen only knows how to show these two.
 */
export const SOURCES = ["linkedin", "manual"] as const;
/** The longest text a paste may hold: `MAX_TEXT_LENGTH` of `propulse/pipeline/manual_offer.py`. */
export const MAX_POSTING_LENGTH = 100_000;

/** Whether the Offer holds its full text (`pasted` or `driven`): a `fetched` one does not yet. */
export function isHydrated(hydration: Hydration): boolean {
  return hydration === "pasted" || hydration === "driven";
}

export function offerPath(ref: number): string {
  return OFFER_PATH.replace("{ref}", String(ref));
}

export function dreamPath(ref: number): string {
  return DREAM_PATH.replace("{ref}", String(ref));
}

export function hydratePath(ref: number): string {
  return HYDRATE_PATH.replace("{ref}", String(ref));
}

export function confirmMatchPath(ref: number): string {
  return CONFIRM_MATCH_PATH.replace("{ref}", String(ref));
}

export function rejectMatchPath(ref: number): string {
  return REJECT_MATCH_PATH.replace("{ref}", String(ref));
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function optional(value: unknown, check: (present: unknown) => boolean): boolean {
  return value === undefined || value === null || check(value);
}

function absent(value: unknown): boolean {
  return value === undefined || value === null;
}

function isStringList(value: unknown): boolean {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

function isPaused(value: unknown): boolean {
  return (
    isRecord(value) &&
    member(PAUSE_REASON_SET, value["reason"]) &&
    typeof value["retry_on"] === "string" &&
    ISO_DATE.test(value["retry_on"])
  );
}

function isOffer(value: unknown): value is OfferSummary {
  if (!isRecord(value)) return false;
  const score = value["score"];
  return (
    typeof value["display_no"] === "number" &&
    typeof value["company"] === "string" &&
    typeof value["title"] === "string" &&
    typeof value["snippet"] === "string" &&
    typeof value["listing_url"] === "string" &&
    typeof value["age_label"] === "string" &&
    typeof value["is_dream"] === "boolean" &&
    typeof value["is_aging"] === "boolean" &&
    typeof value["insufficient_text"] === "boolean" &&
    (SOURCES as readonly unknown[]).includes(value["source"]) &&
    member(HYDRATION_SET, value["hydration"]) &&
    optional(value["location"], (present) => typeof present === "string") &&
    optional(score, (present) => typeof present === "number") &&
    optional(value["score_band"], (present) => member(BAND_SET, present)) &&
    absent(score) === absent(value["score_band"]) &&
    optional(value["rationale"], (present) => typeof present === "string") &&
    optional(value["matched"], isStringList) &&
    optional(value["missed"], isStringList) &&
    optional(value["paused"], isPaused) &&
    optional(value["auto_confirmed"], (present) => typeof present === "boolean") &&
    optional(value["auto_review"], (present) => member(AUTO_REVIEW_SET, present))
  );
}

function isExpectedField(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["label"] === "string" &&
    value["label"] !== "" &&
    member(FIELD_KIND_SET, value["kind"]) &&
    Number.isInteger(value["char_budget"]) &&
    (value["char_budget"] as number) > 0 &&
    member(CONFIDENCE_SET, value["confidence"]) &&
    typeof value["uncertain"] === "boolean" &&
    typeof value["value"] === "string" &&
    optional(value["required"], (present) => typeof present === "boolean") &&
    optional(value["reference"], (present) => typeof present === "string") &&
    optional(value["slot"], (present) => member(SLOT_SET, present)) &&
    optional(value["budget_observed"], (present) => typeof present === "boolean")
  );
}

/** `observed_at`: ISO-8601 UTC with a trailing `Z`, as the server writes it. */
const OBSERVED_AT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/;

/**
 * An observed list names its host and an ISO time, and never stands in as a fallback; an
 * anticipated list has neither host nor time (the server's own rule, mirrored).
 */
function isSourced(value: Record<string, unknown>): boolean {
  const host = value["observed_host"];
  const at = value["observed_at"];
  if (!optional(value["fallback"], (present) => typeof present === "boolean")) return false;
  if (value["source"] === "observed") {
    return (
      typeof host === "string" &&
      host !== "" &&
      typeof at === "string" &&
      OBSERVED_AT.test(at) &&
      value["fallback"] !== true
    );
  }
  return absent(host) && absent(at);
}

/** Whether an Offer's form may be read (story 6.4): readable, or one closed reason. */
export function isFormReadability(value: unknown): boolean {
  if (!isRecord(value) || typeof value["readable"] !== "boolean") return false;
  const reason = value["reason"];
  if (value["readable"]) return absent(reason) && absent(value["board"]);
  return (
    member(UNREADABLE_SET, reason) &&
    (reason === "job_board"
      ? typeof value["board"] === "string" && value["board"] !== ""
      : absent(value["board"]))
  );
}

/** The field list the form is expected to ask for (story 3.3), checked field by field. */
export function isAtsTarget(value: unknown): boolean {
  return (
    isRecord(value) &&
    member(ATS_SET, value["ats"]) &&
    typeof value["recognised"] === "boolean" &&
    member(CONFIDENCE_SET, value["source"]) &&
    typeof value["registry_version"] === "string" &&
    value["registry_version"] !== "" &&
    Array.isArray(value["fields"]) &&
    value["fields"].every(isExpectedField) &&
    // Observed or anticipated, never both (AD-7): every field carries the list's source.
    value["fields"].every((field) => isRecord(field) && field["confidence"] === value["source"]) &&
    isSourced(value)
  );
}

/** The found posting (story 8.4b): its read, its host, its title, its location and its rank. */
function isPostingMatch(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["read_id"] === "string" &&
    typeof value["host"] === "string" &&
    value["host"] !== "" &&
    typeof value["title"] === "string" &&
    optional(value["location"], (present) => typeof present === "string") &&
    Number.isInteger(value["rank"]) &&
    (value["rank"] as number) >= 1
  );
}

/** The posting that confirmed itself (story 9.3): a found posting, its URL and whether it may be set aside. */
function isAutoMatch(value: unknown): boolean {
  return (
    isPostingMatch(value) &&
    isRecord(value) &&
    typeof value["url"] === "string" &&
    value["url"] !== "" &&
    typeof value["rejectable"] === "boolean"
  );
}

/** The generation readiness (story 9.1): a closed state; a reason and a day only when parked. */
function isGenerationReadiness(value: unknown): boolean {
  if (!isRecord(value) || !member(READINESS_SET, value["state"])) return false;
  const reason = value["reason"];
  const retry = value["retry_on"];
  if (value["state"] !== "score_parked") return absent(reason) && absent(retry);
  return member(PAUSE_REASON_SET, reason) && optional(retry, (day) => typeof day === "string" && ISO_DATE.test(day));
}

function asDetail(data: unknown): OfferDetail {
  if (!isOffer(data)) throw unreadable();
  const record = data as Record<string, unknown>;
  const description = record["description"];
  if (description !== null && typeof description !== "string") throw unreadable();
  if (!optional(record["apply_url"], (present) => typeof present === "string")) throw unreadable();
  if (!isAtsTarget(record["field_list"])) throw unreadable();
  if (!isFormReadability(record["form_readability"])) throw unreadable();
  if (!optional(record["job"], isOfferJob)) throw unreadable();
  if (!isAnswerList(record["answers"])) throw unreadable();
  if (!optional(record["posting_match"], isPostingMatch)) throw unreadable();
  if (!optional(record["generation_readiness"], isGenerationReadiness)) throw unreadable();
  if (!optional(record["auto_match"], isAutoMatch)) throw unreadable();
  // A posting that confirmed itself goes with `driven`, and with the flag.
  if (!absent(record["auto_match"]) && (record["hydration"] !== "driven" || record["auto_confirmed"] !== true)) {
    throw unreadable();
  }
  // A found posting goes with `fetched`, and `fetched` with a found posting.
  if ((record["hydration"] === "fetched") !== !absent(record["posting_match"])) throw unreadable();
  return data as OfferDetail;
}

/** The default queue, in the server's order. */
export async function listOffers(fetcher: Fetcher = fetch): Promise<OfferSummary[]> {
  return (await listOffersPage(fetcher)).offers;
}

/**
 * The default queue, with how many Offers are hidden as lines of a digest's layout (quick fix
 * QF-1, `meta.chrome_hidden`, 0 when absent); they are in no list, apart from the
 * below-threshold count (`meta.hidden`).
 */
export interface OfferPage {
  offers: OfferSummary[];
  chromeHidden: number;
  /** Why overnight generation is paused (story 9.4, `meta.auto_generation`); `null` when not. */
  autoPause: AutoPause | null;
}

/** Why overnight generation is paused (story 9.4): a hosted role, or the month's cost cap. */
export type AutoPause =
  | { reason: "hosted_role"; role: string }
  | { reason: "cost_cap_month" };

/** `meta.auto_generation`: absent or `null` is no pause; anything else unreadable. */
function asAutoPause(value: unknown): AutoPause | null {
  if (absent(value)) return null;
  if (!isRecord(value)) throw unreadable();
  if (value["reason"] === "cost_cap_month") return { reason: "cost_cap_month" };
  const role = value["role"];
  if (value["reason"] === "hosted_role" && typeof role === "string" && role !== "") {
    return { reason: "hosted_role", role };
  }
  throw unreadable();
}

/** `GET /api/offers` with its `meta.chrome_hidden`. */
export async function listOffersPage(fetcher: Fetcher = fetch): Promise<OfferPage> {
  const { data, meta } = await requestEnvelope(fetcher, OFFERS_PATH, readInit());
  if (!Array.isArray(data) || !data.every(isOffer)) throw unreadable();
  const count = isRecord(meta) ? (meta["chrome_hidden"] ?? 0) : 0;
  if (typeof count !== "number" || !Number.isInteger(count) || count < 0) throw unreadable();
  const autoPause = isRecord(meta) ? asAutoPause(meta["auto_generation"]) : null;
  return { offers: data, chromeHidden: count, autoPause };
}

/** One Offer by its number, with its text (`null` when only a snippet is known). */
export async function readOffer(ref: number, fetcher: Fetcher = fetch): Promise<OfferDetail> {
  return asDetail(await requestData(fetcher, offerPath(ref), readInit()));
}

/** File the Offer as a dream role, or take it out; resolves with the Offer as stored. */
export async function setDream(
  ref: number,
  isDream: boolean,
  fetcher: Fetcher = fetch,
): Promise<OfferDetail> {
  const body: DreamBody = { is_dream: isDream };
  return asDetail(await requestData(fetcher, dreamPath(ref), writeInit("PUT", body)));
}

/**
 * Store the pasted full text of Offer `ref`, and its apply URL when one is given (trimmed; a
 * blank one is sent as none); resolves with the Offer as stored, its hydration now `pasted`. The server checks
 * the text and the URL and stores the URL as given; nothing is generated. With blank text, the
 * server reads the posting at the URL when it can (story 8.4c) and the Offer becomes `driven`.
 */
export function scorePath(ref: number): string {
  return SCORE_PATH.replace("{ref}", String(ref));
}

/** Score the Offer now (`POST /api/offers/{ref}/score`): the Brief's `Noter maintenant` (9.1). */
export async function scoreOffer(ref: number, fetcher: Fetcher = fetch): Promise<void> {
  await requestData(fetcher, scorePath(ref), writeInit("POST"), SCORE_TIMEOUT_MS);
}

export async function hydrateOffer(
  ref: number,
  text: string,
  applyUrl: string,
  fetcher: Fetcher = fetch,
): Promise<OfferDetail> {
  const url = applyUrl.trim();
  const body: HydrateBody = { text, apply_url: url === "" ? null : url };
  const data = await requestData(fetcher, hydratePath(ref), writeInit("POST", body));
  if (!isRecord(data)) throw unreadable();
  return asDetail(data["offer"]);
}

/**
 * Confirm the posting found for Offer `ref` (story 8.4b), naming the read Bruno saw; resolves
 * with the Offer as stored, its hydration now `driven`. A read that is no longer the proposal,
 * or an Offer pasted meanwhile, is refused by the server.
 */
export async function confirmMatch(
  ref: number,
  readId: string,
  fetcher: Fetcher = fetch,
): Promise<OfferDetail> {
  const body: MatchBody = { read_id: readId };
  const data = await requestData(fetcher, confirmMatchPath(ref), writeInit("POST", body));
  if (!isRecord(data)) throw unreadable();
  return asDetail(data["offer"]);
}

/**
 * Reject the posting found for Offer `ref`; resolves with the Offer as now shown: the next
 * found posting, read by the server if needed, or none (the paste path). With `automatic`, the
 * read is the posting that confirmed itself (story 9.3: `Ce n'est pas elle`).
 */
export async function rejectMatch(
  ref: number,
  readId: string,
  fetcher: Fetcher = fetch,
  automatic = false,
): Promise<OfferDetail> {
  const body: MatchBody = automatic ? { read_id: readId, kind: "auto_confirmed" } : { read_id: readId };
  return asDetail(await requestData(fetcher, rejectMatchPath(ref), writeInit("POST", body)));
}
