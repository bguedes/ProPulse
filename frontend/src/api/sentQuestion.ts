/**
 * `Tu l'as envoyée ?` (story 9.6): `GET` and `POST /api/offers/{ref}/form/prefill/sent`.
 *
 * The Brief read carries the question about the latest handed-over fill (`sent_question`). While
 * that fill's window is open or unknown, the Brief reads the question again through the `GET`, at
 * most every `SENT_POLL_MS` and only while the page is visible, for at most `SENT_POLL_LIMIT`
 * reads per opening; once the window is closed (or its closing presumed), it asks. The `POST`
 * records that the question was shown (once per opening, never when presumed) or Bruno's
 * `Pas encore`. Both requests carry the client header: the server refuses them otherwise.
 * Neither marks anything: `Oui` calls the existing mark route with the version that fill typed.
 * Every type comes from `schema.ts`; the server's `window` says whether to wait or to ask.
 */
import { CLIENT_HEADER, CLIENT_VALUE, type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type SentQuestion = Schemas["SentQuestion"];
export type SentQuestionState = Schemas["SentQuestionState"];
export type WindowState = Schemas["WindowState"];
export type SentEvent = "shown" | "not_yet";

const SENT_PATH = "/api/offers/{ref}/form/prefill/sent" satisfies keyof paths;

/** How often the Brief asks again while the handed-over window is open (the 9.6 decision: 5 s). */
export const SENT_POLL_MS = 5000;
/**
 * The most re-reads per opening of the Brief: one hour of waiting. The server presumes a window
 * closed after the same hour (`propulse.domain.sent_question.PRESUME_CLOSED_AFTER`), so the next
 * opening asks.
 */
export const SENT_POLL_LIMIT = 720;

const WINDOW_SET = { open: true, closed: true, unknown: true } as const satisfies Record<WindowState, true>;

function flag(value: unknown): boolean {
  return value === undefined || typeof value === "boolean";
}

/** The guarded `GET`: the client header, like a write, since it may ask the companion. */
function guardedRead(): RequestInit {
  return { method: "GET", headers: { Accept: "application/json", [CLIENT_HEADER]: CLIENT_VALUE } };
}

export function sentPath(ref: number): string {
  return SENT_PATH.replace("{ref}", String(ref));
}

export function isSentQuestion(value: unknown): value is SentQuestion {
  return (
    isRecord(value) &&
    typeof value["fill_ref"] === "string" &&
    value["fill_ref"] !== "" &&
    Number.isInteger(value["package_version"]) &&
    (value["package_version"] as number) >= 1 &&
    typeof value["window"] === "string" &&
    Object.hasOwn(WINDOW_SET, value["window"]) &&
    ["page_acted", "site_checked", "again", "presumed", "stale"].every((key) => flag(value[key])) &&
    // A presumed closing is a closed window; the server never presumes an open one.
    (value["presumed"] !== true || value["window"] === "closed")
  );
}

function stateOf(data: unknown): SentQuestionState {
  if (!isRecord(data)) throw unreadable();
  const question = data["question"] ?? null;
  if (question !== null && !isSentQuestion(question)) throw unreadable();
  if (data["recorded"] !== undefined && typeof data["recorded"] !== "boolean") throw unreadable();
  return { question, recorded: data["recorded"] === true };
}

/** The question about Offer `ref`'s latest pre-fill, read again; `question` is `null` without one. */
export async function readSentQuestion(ref: number, fetcher: Fetcher = fetch): Promise<SentQuestionState> {
  return stateOf(await requestData(fetcher, sentPath(ref), guardedRead()));
}

/** Record that the question about `fillRef` was shown, or Bruno's `Pas encore`. */
export async function recordSent(
  ref: number,
  fillRef: string,
  event: SentEvent,
  fetcher: Fetcher = fetch,
): Promise<SentQuestionState> {
  return stateOf(await requestData(fetcher, sentPath(ref), writeInit("POST", { fill_ref: fillRef, event })));
}

export interface SentQuestionApi {
  read: (ref: number) => Promise<SentQuestionState>;
  record: (ref: number, fillRef: string, event: SentEvent) => Promise<SentQuestionState>;
}

/** The API over `fetcher`: the only requests the question sends besides the mark and the check. */
export function sentQuestionApi(fetcher: Fetcher): SentQuestionApi {
  return {
    read: (ref) => readSentQuestion(ref, fetcher),
    record: (ref, fillRef, event) => recordSent(ref, fillRef, event, fetcher),
  };
}

export const SERVER_SENT_QUESTION: SentQuestionApi = sentQuestionApi((input, init) => fetch(input, init));
