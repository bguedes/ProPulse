/**
 * One request to the app, answered in the `{ok, data, error, meta}` envelope.
 *
 * A transport failure, an unreadable answer, a refusal and a request that outlives its
 * deadline all become an `ApiRequestError` whose `message` is displayable: the server's own
 * message when it gave one. Every request has a deadline (`REQUEST_TIMEOUT_MS` unless the
 * caller gives a longer one): past it, the request is aborted, so no screen waits forever.
 *
 * A refusal with the code `cost_cap_exceeded`, from any request sent here, is also announced to
 * the listeners of `onCostCapRefusal` (the cost meter and its modal, story 2.7), after which the
 * caller still receives the error as usual.
 */
import { NO_ANSWER, NO_ANSWER_IN_TIME, UNREADABLE } from "../copy/shell";
import type { components } from "./schema";

type ApiError = components["schemas"]["ApiError"];

export type Fetcher = (input: string, init?: RequestInit) => Promise<Response>;

export const CLIENT_HEADER = "X-ProPulse-Client";
export const CLIENT_VALUE = "app";
/** The default deadline of a request. */
export const REQUEST_TIMEOUT_MS = 30_000;
/** The error code of a hosted model call refused by the monthly cost cap. */
export const COST_CAP_EXCEEDED = "cost_cap_exceeded";

/**
 * A request the app refused or could not serve; `message` names the remedy, and `detail` lists
 * the offending strings when the app gave some (`cv_not_faithful`), else it is empty.
 */
export class ApiRequestError extends Error {
  readonly code: string;
  readonly detail: readonly string[];

  constructor(code: string, message: string, detail: readonly string[] = []) {
    super(message);
    this.name = "ApiRequestError";
    this.code = code;
    this.detail = detail;
  }
}

type RefusalListener = (error: ApiRequestError) => void;

const refusalListeners = new Set<RefusalListener>();

/** Listen for `cost_cap_exceeded` refusals from any request; returns the unsubscribe. */
export function onCostCapRefusal(listener: RefusalListener): () => void {
  refusalListeners.add(listener);
  return () => {
    refusalListeners.delete(listener);
  };
}

function announceRefusal(error: ApiRequestError): void {
  if (error.code !== COST_CAP_EXCEEDED) return;
  for (const listener of [...refusalListeners]) {
    try {
      listener(error);
    } catch {
      // A listener's failure never changes the caller's error.
    }
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function unreadable(): ApiRequestError {
  return new ApiRequestError("unreadable", UNREADABLE);
}

function asDetail(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null;
  const strings = value.filter((item): item is string => typeof item === "string");
  return strings.length === value.length ? strings : null;
}

function asError(value: unknown): ApiError | null {
  if (!isRecord(value)) return null;
  const { code, message } = value;
  if (typeof code !== "string" || typeof message !== "string") return null;
  return { code, message, detail: asDetail(value["detail"]) };
}

/** `GET` headers; a state-changing request adds the client header and a JSON body. */
export function readInit(): RequestInit {
  return { method: "GET", headers: { Accept: "application/json" } };
}

export function writeInit(method: "POST" | "PUT" | "DELETE", body?: unknown): RequestInit {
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
  return (await requestEnvelope(fetcher, path, init, timeoutMs)).data;
}

/** Send one request; resolve with the envelope's `data` and `meta` when `ok`. */
export async function requestEnvelope(
  fetcher: Fetcher,
  path: string,
  init: RequestInit,
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<{ data: unknown; meta: unknown }> {
  const { response, body } = await answer(fetcher, path, init, timeoutMs);
  if (!isRecord(body)) throw unreadable();
  if (!response.ok || body["ok"] !== true) {
    const error = asError(body["error"]);
    if (error === null) throw unreadable();
    const refused = new ApiRequestError(error.code, error.message, error.detail ?? []);
    announceRefusal(refused);
    throw refused;
  }
  return { data: body["data"], meta: body["meta"] };
}

/** The displayable reason of any failure. */
export function reasonOf(err: unknown): string {
  return err instanceof Error && err.message !== "" ? err.message : NO_ANSWER;
}
