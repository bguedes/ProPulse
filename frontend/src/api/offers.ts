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
 */
import {
  type Fetcher,
  isRecord,
  readInit,
  requestData,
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
export type Hydration = Schemas["Hydration"];
export type Paused = Schemas["Paused"];
export type PauseReason = Schemas["PauseReason"];
export type AtsTarget = Schemas["AtsTarget"];
export type AtsType = Schemas["AtsType"];
export type ExpectedField = Schemas["ExpectedField"];
export type FieldKind = Schemas["FieldKind"];
export type Confidence = Schemas["Confidence"];
type DreamBody =
  paths["/api/offers/{ref}/dream"]["put"]["requestBody"]["content"]["application/json"];
type HydrateBody =
  paths["/api/offers/{ref}/hydrate"]["post"]["requestBody"]["content"]["application/json"];

export const OFFERS_PATH = "/api/offers" satisfies keyof paths;
const OFFER_PATH = "/api/offers/{ref}" satisfies keyof paths;
const DREAM_PATH = "/api/offers/{ref}/dream" satisfies keyof paths;
const HYDRATE_PATH = "/api/offers/{ref}/hydrate" satisfies keyof paths;

/** Every band and hydration, exhaustively: a value added to the schema fails the type-check. */
const BAND_SET = { high: true, mid: true, low: true } as const satisfies Record<ScoreBand, true>;
const HYDRATION_SET = {
  snippet_only: true,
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
} as const satisfies Record<FieldKind, true>;
const CONFIDENCE_SET = { anticipated: true } as const satisfies Record<Confidence, true>;
/** A calendar date as the server sends it: `YYYY-MM-DD`. */
const ISO_DATE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
/**
 * The sources the server writes (`propulse/domain/offers.py`: `linkedin`, `manual`). The schema
 * types `source` as a string; the screen only knows how to show these two.
 */
export const SOURCES = ["linkedin", "manual"] as const;
/** The longest text a paste may hold: `MAX_TEXT_LENGTH` of `propulse/pipeline/manual_offer.py`. */
export const MAX_POSTING_LENGTH = 100_000;

export function offerPath(ref: number): string {
  return OFFER_PATH.replace("{ref}", String(ref));
}

export function dreamPath(ref: number): string {
  return DREAM_PATH.replace("{ref}", String(ref));
}

export function hydratePath(ref: number): string {
  return HYDRATE_PATH.replace("{ref}", String(ref));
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
    (SOURCES as readonly unknown[]).includes(value["source"]) &&
    member(HYDRATION_SET, value["hydration"]) &&
    optional(value["location"], (present) => typeof present === "string") &&
    optional(score, (present) => typeof present === "number") &&
    optional(value["score_band"], (present) => member(BAND_SET, present)) &&
    absent(score) === absent(value["score_band"]) &&
    optional(value["rationale"], (present) => typeof present === "string") &&
    optional(value["matched"], isStringList) &&
    optional(value["missed"], isStringList) &&
    optional(value["paused"], isPaused)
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
    typeof value["value"] === "string"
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
    value["fields"].every(isExpectedField)
  );
}

function asDetail(data: unknown): OfferDetail {
  if (!isOffer(data)) throw unreadable();
  const record = data as Record<string, unknown>;
  const description = record["description"];
  if (description !== null && typeof description !== "string") throw unreadable();
  if (!optional(record["apply_url"], (present) => typeof present === "string")) throw unreadable();
  if (!isAtsTarget(record["field_list"])) throw unreadable();
  if (!optional(record["job"], isOfferJob)) throw unreadable();
  if (!isAnswerList(record["answers"])) throw unreadable();
  return data as OfferDetail;
}

/** The default queue, in the server's order. */
export async function listOffers(fetcher: Fetcher = fetch): Promise<OfferSummary[]> {
  const data = await requestData(fetcher, OFFERS_PATH, readInit());
  if (!Array.isArray(data) || !data.every(isOffer)) throw unreadable();
  return data;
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
 * the text and the URL, stores the URL as given and never fetches it; nothing is generated.
 */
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
