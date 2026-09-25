/**
 * One request to the app, answered in the `{ok, data, error, meta}` envelope.
 *
 * A transport failure, an unreadable answer, a refusal and a request that outlives its
 * deadline all become an `ApiRequestError` whose `message` is displayable: the server's own
 * message when it gave one. Every request has a deadline (`REQUEST_TIMEOUT_MS` unless the
 * caller gives a longer one): past it, the request is aborted, so no screen waits forever.
 */
import { NO_ANSWER, NO_ANSWER_IN_TIME, UNREADABLE } from "../copy/shell";
import type { components } from "./schema";

type ApiError = components["schemas"]["ApiError"];

export type Fetcher = (input: string, init?: RequestInit) => Promise<Response>;

export const CLIENT_HEADER = "X-ProPulse-Client";
export const CLIENT_VALUE = "app";
/** The default deadline of a request. */
export const REQUEST_TIMEOUT_MS = 30_000;

/** A request the app refused or could not serve; `message` names the remedy. */
export class ApiRequestError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "ApiRequestError";
    this.code = code;
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function unreadable(): ApiRequestError {
  return new ApiRequestError("unreadable", UNREADABLE);
}

function asError(value: unknown): ApiError | null {
  if (!isRecord(value)) return null;
  const { code, message } = value;
  return typeof code === "string" && typeof message === "string" ? { code, message } : null;
}

/** `GET` headers; a state-changing request adds the client header and a JSON body. */
export function readInit(): RequestInit {
  return { method: "GET", headers: { Accept: "application/json" } };
}

export function writeInit(method: "POST" | "PUT", body?: unknown): RequestInit {
  const headers: Record<string, string> = {
    Accept: "application/json",
    [CLIENT_HEADER]: CLIENT_VALUE,
  };
  if (body === undefined) return { method, headers };
  return {
    method,
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
}

function timedOut(): ApiRequestError {
  return new ApiRequestError("timeout", NO_ANSWER_IN_TIME);
}

/**
 * Read `path`'s answer and body within `timeoutMs`. The request is aborted at the deadline
 * (its signal, like `AbortSignal.timeout`, but on the page's timers), and the wait is raced
 * against it too, so a fetcher that ignores the signal cannot hang the caller either.
 */
async function answer(
  fetcher: Fetcher,
  path: string,
  init: RequestInit,
  timeoutMs: number,
): Promise<{ response: Response; body: unknown }> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(timedOut());
    }, timeoutMs);
  });
  const exchange = async (): Promise<{ response: Response; body: unknown }> => {
    let response: Response;
    try {
      response = await fetcher(path, { ...init, signal: controller.signal });
    } catch {
      throw controller.signal.aborted
        ? timedOut()
        : new ApiRequestError("unreachable", NO_ANSWER);
    }
    try {
      return { response, body: await response.json() };
    } catch {
      throw controller.signal.aborted ? timedOut() : unreadable();
    }
  };
  try {
    return await Promise.race([exchange(), deadline]);
  } finally {
    clearTimeout(timer);
  }
}

/** Send one request; resolve with the envelope's `data` when `ok`. */
export async function requestData(
  fetcher: Fetcher,
  path: string,
  init: RequestInit,
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<unknown> {
  const { response, body } = await answer(fetcher, path, init, timeoutMs);
  if (!isRecord(body)) throw unreadable();
  if (!response.ok || body["ok"] !== true) {
    const error = asError(body["error"]);
    throw error === null ? unreadable() : new ApiRequestError(error.code, error.message);
  }
  return body["data"];
}

/** The displayable reason of any failure. */
export function reasonOf(err: unknown): string {
  return err instanceof Error && err.message !== "" ? err.message : NO_ANSWER;
}
