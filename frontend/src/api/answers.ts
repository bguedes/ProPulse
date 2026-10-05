/**
 * The drafted answers to an Offer's open questions (story 3.8): `PUT` stores Bruno's text for
 * one field, `DELETE` clears it so the draft stands again. Both answer the field's view, the
 * draft merged with the edit and its flags computed by the server on the text shown.
 *
 * The field is a label (`Cover letter / motivation`), encoded into the path whole, a `/`
 * included. Every request goes through `requestData`, so the client header, the deadline and
 * the refusals behave as on every other request; an answer is checked before it is used.
 */
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type AnswerView = Schemas["AnswerView"];
export type AnswerLanguage = Schemas["AnswerLanguage"];
export type ToneViolation = Schemas["ToneViolation"];
export type InventedClaim = Schemas["InventedClaim"];
type ToneRule = Schemas["ToneRule"];
type ClaimCheck = Schemas["ClaimCheck"];
type FabricationReason = Schemas["FabricationReason"];
type AnswerBody =
  paths["/api/offers/{ref}/answers/{field}"]["put"]["requestBody"]["content"]["application/json"];

const ANSWER_PATH = "/api/offers/{ref}/answers/{field}" satisfies keyof paths;
/** The longest answer the server stores: `MAX_EDIT_LENGTH` of `propulse/domain/answers.py`. */
export const MAX_ANSWER_LENGTH = 20_000;

/** Every tone rule and answer language, exhaustively: a value added to the schema fails the type-check. */
const TONE_RULE_SET = {
  banned_phrase: true,
  sentence_length: true,
  em_dash: true,
} as const satisfies Record<ToneRule, true>;
const LANGUAGE_SET = { en: true, fr: true } as const satisfies Record<AnswerLanguage, true>;
const CLAIM_CHECK_SET = { passed: true, flagged: true } as const satisfies Record<ClaimCheck, true>;
const REASON_SET = {
  not_extracted: true,
  no_source: true,
  unknown_source: true,
  numbers_differ: true,
  name_differs: true,
} as const satisfies Record<FabricationReason, true>;

export function answerPath(ref: number, field: string): string {
  return ANSWER_PATH.replace("{ref}", String(ref)).replace("{field}", encodeURIComponent(field));
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

export function isViolation(value: unknown): boolean {
  return (
    isRecord(value) &&
    member(TONE_RULE_SET, value["rule"]) &&
    typeof value["phrase"] === "string" &&
    (value["detail"] === undefined || typeof value["detail"] === "string")
  );
}

export function isInventedClaim(value: unknown): value is InventedClaim {
  return isRecord(value) && typeof value["text"] === "string" && member(REASON_SET, value["reason"]);
}

/** A view's claim fields: the invented claims, and the check (`null` or absent: not checked). */
function hasClaimFields(value: Record<string, unknown>): boolean {
  const claims = value["invented_claims"];
  const check = value["claim_check"];
  return (
    Array.isArray(claims) &&
    claims.every(isInventedClaim) &&
    (check === undefined || check === null || member(CLAIM_CHECK_SET, check))
  );
}

/** One field's view, checked field by field; a closed value this client does not know fails it. */
export function isAnswerView(value: unknown): value is AnswerView {
  if (!isRecord(value)) return false;
  const draft = value["draft"];
  const mismatch = value["language_mismatch"];
  return (
    typeof value["field"] === "string" &&
    value["field"] !== "" &&
    Number.isInteger(value["char_budget"]) &&
    (value["char_budget"] as number) > 0 &&
    (draft === undefined || draft === null || typeof draft === "string") &&
    typeof value["edited"] === "boolean" &&
    typeof value["text"] === "string" &&
    typeof value["over_budget"] === "boolean" &&
    Array.isArray(value["tone_violations"]) &&
    value["tone_violations"].every(isViolation) &&
    (mismatch === undefined || mismatch === null || member(LANGUAGE_SET, mismatch)) &&
    typeof value["draft_changed"] === "boolean" &&
    typeof value["asked"] === "boolean" &&
    typeof value["stale"] === "boolean" &&
    (value["question_changed"] === undefined || typeof value["question_changed"] === "boolean") &&
    hasClaimFields(value)
  );
}

/** An Offer detail's `answers`: a list of views, or `null`/absent before any draft or edit. */
export function isAnswerList(value: unknown): boolean {
  return (
    value === undefined || value === null || (Array.isArray(value) && value.every(isAnswerView))
  );
}

function asView(data: unknown): AnswerView {
  if (!isAnswerView(data)) throw unreadable();
  return data;
}

/**
 * The most bytes of `keepalive` bodies in flight at once: the browser refuses a `keepalive`
 * request past 64 KiB in total, so the running total stays under 60 KiB.
 */
export const KEEPALIVE_BUDGET_BYTES = 60 * 1024;

let keepaliveInFlight = 0;

/** A body's size on the wire, in UTF-8 bytes. */
export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

/**
 * Store `text` as Bruno's answer to `field` of Offer `ref`; resolves with the field's view.
 * `keepalive` lets the request outlive the page (a save sent as the pane goes); it is used only
 * while the running total of `keepalive` bodies in flight stays under the budget, and the
 * request is sent without it otherwise.
 */
export async function putAnswer(
  ref: number,
  field: string,
  text: string,
  fetcher: Fetcher = fetch,
  keepalive = false,
): Promise<AnswerView> {
  const body: AnswerBody = { text };
  const base = writeInit("PUT", body);
  const bytes = utf8Bytes(String(base.body));
  const kept = keepalive && keepaliveInFlight + bytes <= KEEPALIVE_BUDGET_BYTES;
  if (kept) keepaliveInFlight += bytes;
  const init = kept ? { ...base, keepalive: true } : base;
  try {
    return asView(await requestData(fetcher, answerPath(ref, field), init));
  } finally {
    if (kept) keepaliveInFlight -= bytes;
  }
}

/** Clear Bruno's answer to `field` of Offer `ref`, so the draft stands; resolves with the view. */
export async function deleteAnswer(
  ref: number,
  field: string,
  fetcher: Fetcher = fetch,
): Promise<AnswerView> {
  return asView(await requestData(fetcher, answerPath(ref, field), writeInit("DELETE")));
}

export interface AnswersApi {
  save: (ref: number, field: string, text: string, keepalive: boolean) => Promise<AnswerView>;
  clear: (ref: number, field: string) => Promise<AnswerView>;
}

/** The API over `fetcher`: the only requests the answers grid sends. */
export function answersApi(fetcher: Fetcher): AnswersApi {
  return {
    save: (ref, field, text, keepalive) => putAnswer(ref, field, text, fetcher, keepalive),
    clear: (ref, field) => deleteAnswer(ref, field, fetcher),
  };
}

export const SERVER_ANSWERS: AnswersApi = answersApi((input, init) => fetch(input, init));
