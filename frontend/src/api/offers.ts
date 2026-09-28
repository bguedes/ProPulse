/**
 * The Offers: `GET /api/offers` (the default queue, slim rows), `GET /api/offers/{ref}` (one
 * Offer, its text included) and `PUT /api/offers/{ref}/dream`.
 *
 * Every type comes from `schema.ts`, generated from the app's OpenAPI schema; none is written
 * by hand. The band, the age and the aging flag are the server's (AD-17): nothing here
 * computes them. An answer is checked field by field before it is used: a closed value this
 * client does not know (a band, a hydration, a source) makes the answer unreadable, never a
 * blank label.
 */
import {
  type Fetcher,
  isRecord,
  readInit,
  requestData,
  unreadable,
  writeInit,
} from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type OfferSummary = Schemas["OfferSummary"];
export type OfferDetail = Schemas["OfferDTO"];
export type ScoreBand = Schemas["ScoreBand"];
export type Hydration = Schemas["Hydration"];
export type Paused = Schemas["Paused"];
export type PauseReason = Schemas["PauseReason"];
type DreamBody =
  paths["/api/offers/{ref}/dream"]["put"]["requestBody"]["content"]["application/json"];

export const OFFERS_PATH = "/api/offers" satisfies keyof paths;
const OFFER_PATH = "/api/offers/{ref}" satisfies keyof paths;
const DREAM_PATH = "/api/offers/{ref}/dream" satisfies keyof paths;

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
/** A calendar date as the server sends it: `YYYY-MM-DD`. */
const ISO_DATE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
/**
 * The sources the server writes (`propulse/domain/offers.py`: `linkedin`, `manual`). The schema
 * types `source` as a string; the screen only knows how to show these two.
 */
export const SOURCES = ["linkedin", "manual"] as const;

export function offerPath(ref: number): string {
  return OFFER_PATH.replace("{ref}", String(ref));
}

export function dreamPath(ref: number): string {
  return DREAM_PATH.replace("{ref}", String(ref));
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

function asDetail(data: unknown): OfferDetail {
  if (!isOffer(data)) throw unreadable();
  const description = (data as Record<string, unknown>)["description"];
  if (description !== null && typeof description !== "string") throw unreadable();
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
