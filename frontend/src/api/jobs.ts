/**
 * The generation jobs (story 3.7): `POST /api/offers/{ref}/generate` starts one (or answers the
 * one in flight), `GET /api/jobs/{id}` reads it once with every event, and
 * `GET /api/jobs/{id}/events` streams its events as server-sent events, followed with the
 * browser's `EventSource`: `id:` is the event's `seq`, `data:` the event as JSON, and a final
 * `end` event closes it. A dropped stream is reconnected by the browser with `Last-Event-ID`.
 *
 * A start names its scope (story 9.2): `full` (the CV, then the answers; the default) or
 * `answers` (`?scope=answers`: the answers only, never forced, against the stored adaptation).
 * A job of either scope in flight is answered whatever was asked, its `scope` in the reply.
 *
 * The start goes through `requestData`, so the cost cap modal and the refusals behave as on
 * every other request. Every type comes from `schema.ts`; an answer is checked before it is
 * used, and an unknown closed value makes it unreadable.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

/**
 * A start's answer. Story 9.4's `joined` (an overnight job in flight is now the user's) and
 * `queued_after` (the request runs right after it) are always sent; an older server leaves them
 * out, read as `false`.
 */
export type JobStarted = Omit<Schemas["JobStarted"], "joined" | "queued_after"> &
  Partial<Pick<Schemas["JobStarted"], "joined" | "queued_after">>;
export type JobView = Schemas["JobView"];
export type JobEvent = Schemas["JobEvent"];
export type JobStatus = Schemas["JobStatus"];
export type JobResult = Schemas["JobResult"];
export type OfferJob = Schemas["OfferJob"];
export type JobScope = Schemas["JobScope"];

const GENERATE_PATH = "/api/offers/{ref}/generate" satisfies keyof paths;
const JOB_PATH = "/api/jobs/{job_id}" satisfies keyof paths;
const EVENTS_PATH = "/api/jobs/{job_id}/events" satisfies keyof paths;

/** The named event the server sends after a job's final event, before it closes the stream. */
export const END_EVENT = "end";
/** `EventSource.CLOSED`: the browser gave up and will not reconnect. */
export const STREAM_CLOSED = 2;

const JOB_STATUS_SET = {
  queued: true,
  running: true,
  finished: true,
} as const satisfies Record<JobStatus, true>;
const RESULT_SET = { ok: true, degraded: true, failed: true } as const satisfies Record<
  JobResult,
  true
>;
const EVENT_STATUS_SET = {
  running: true,
  ok: true,
  degraded: true,
  failed: true,
} as const satisfies Record<Schemas["EventStatus"], true>;
const STAGE_SET = { adapt: true, answers: true } as const satisfies Record<
  Schemas["StageName"],
  true
>;
const SCOPE_SET = { full: true, answers: true } as const satisfies Record<JobScope, true>;

/** The part of an `EventSource` the panel uses; a test hands a fake one. */
export interface EventSourceLike {
  readonly readyState: number;
  onmessage: ((event: MessageEvent) => void) | null;
  onerror: ((event: Event) => void) | null;
  addEventListener: (type: string, listener: () => void) => void;
  close: () => void;
}

export type EventSourceFactory = (url: string) => EventSourceLike;

/** The start's path: `?force=true` for a forced full job, `?scope=answers` for the answers only. */
export function generatePath(ref: number, force: boolean, scope: JobScope = "full"): string {
  const path = GENERATE_PATH.replace("{ref}", String(ref));
  if (scope === "answers") return `${path}?scope=answers`;
  return force ? `${path}?force=true` : path;
}

export function jobPath(jobId: string): string {
  return JOB_PATH.replace("{job_id}", encodeURIComponent(jobId));
}

export function jobEventsPath(jobId: string): string {
  return EVENTS_PATH.replace("{job_id}", encodeURIComponent(jobId));
}

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

/** An absent scope reads as `full` (a server before story 9.2); an unknown one fails the answer. */
function isScope(value: unknown): boolean {
  return value === undefined || member(SCOPE_SET, value);
}

function isCount(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 0;
}

export function isJobEvent(value: unknown): value is JobEvent {
  return (
    isRecord(value) &&
    member(STAGE_SET, value["stage"]) &&
    member(EVENT_STATUS_SET, value["status"]) &&
    typeof value["annotation"] === "string" &&
    Number.isInteger(value["seq"]) &&
    (value["seq"] as number) >= 1 &&
    typeof value["at"] === "string"
  );
}

/** An Offer detail's latest job (`{job_id, status, result}`), checked; `null` stays `null`. */
export function isOfferJob(value: unknown): value is OfferJob {
  return (
    isRecord(value) &&
    typeof value["job_id"] === "string" &&
    member(JOB_STATUS_SET, value["status"]) &&
    (value["result"] === undefined ||
      value["result"] === null ||
      member(RESULT_SET, value["result"])) &&
    isScope(value["scope"])
  );
}

export function isSummary(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value["cache_hit"] === "boolean" &&
    isCount(value["tone_flags"]) &&
    isCount(value["keyword_flags"]) &&
    isCount(value["answers"]) &&
    isCount(value["answer_flags"]) &&
    isCount(value["answers_unchecked"]) &&
    ["answers_drafted", "answers_kept", "answer_flags_new"].every(
      (key) => value[key] === undefined || isCount(value[key]),
    ) &&
    (value["answers_result"] === undefined ||
      value["answers_result"] === null ||
      member(RESULT_SET, value["answers_result"])) &&
    (value["answers_reason"] === undefined || isNullableString(value["answers_reason"]))
  );
}

function isNullableString(value: unknown): boolean {
  return value === null || typeof value === "string";
}

function isDisplayNo(value: unknown): boolean {
  return Number.isInteger(value) && (value as number) >= 1;
}

function isJobView(value: unknown): value is JobView {
  return (
    isRecord(value) &&
    typeof value["job_id"] === "string" &&
    typeof value["offer_id"] === "string" &&
    isDisplayNo(value["display_no"]) &&
    typeof value["url"] === "string" &&
    member(JOB_STATUS_SET, value["status"]) &&
    (value["result"] === null || member(RESULT_SET, value["result"])) &&
    isNullableString(value["reason"]) &&
    typeof value["force"] === "boolean" &&
    isScope(value["scope"]) &&
    isSummary(value["summary"]) &&
    typeof value["created_at"] === "string" &&
    isNullableString(value["finished_at"]) &&
    Array.isArray(value["events"]) &&
    value["events"].every(isJobEvent)
  );
}

function isJobStarted(value: unknown): value is JobStarted {
  return (
    isRecord(value) &&
    typeof value["job_id"] === "string" &&
    typeof value["created"] === "boolean" &&
    isDisplayNo(value["display_no"]) &&
    typeof value["force_ignored"] === "boolean" &&
    isScope(value["scope"]) &&
    ["joined", "queued_after"].every((key) => value[key] === undefined || typeof value[key] === "boolean")
  );
}

/** The package page of Offer `displayNo`: `/offers/<n>/package`, built from its number alone. */
export function offerPackagePath(displayNo: number): string {
  return `/offers/${displayNo}/package`;
}

/** The package page path the job's `url` names: `/offers/<n>/package`. */
const PACKAGE_PAGE = /^\/offers\/\d+\/package$/;

/**
 * The path of a job's package page, from its `url` (the app's absolute URL, or a path), or
 * `null` when it is not an http(s) URL naming a package page: nothing else is ever linked.
 */
export function packagePath(url: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(url, "http://app.invalid");
  } catch {
    return null;
  }
  const web = parsed.protocol === "http:" || parsed.protocol === "https:";
  return web && PACKAGE_PAGE.test(parsed.pathname) ? parsed.pathname : null;
}

/** One stream message's `data`, as an event; `null` when it is not one. */
export function parseJobEvent(data: unknown): JobEvent | null {
  if (typeof data !== "string") return null;
  try {
    const parsed: unknown = JSON.parse(data);
    return isJobEvent(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

/**
 * Start a generation for Offer `ref`, or join the one in flight; `force` calls the models again;
 * `scope: "answers"` redoes only the answers (story 9.2).
 */
export async function startGeneration(
  ref: number,
  force: boolean,
  fetcher: Fetcher = fetch,
  scope: JobScope = "full",
): Promise<JobStarted> {
  const data = await requestData(fetcher, generatePath(ref, force, scope), writeInit("POST"));
  if (!isJobStarted(data)) throw unreadable();
  return data;
}

/** The job and every event it has, read once. */
export async function readJob(jobId: string, fetcher: Fetcher = fetch): Promise<JobView> {
  const data = await requestData(fetcher, jobPath(jobId), readInit());
  if (!isJobView(data)) throw unreadable();
  return data;
}

export interface GenerationApi {
  /** Start (or join) a job; `scope` is `full` when absent. */
  start: (ref: number, force: boolean, scope?: JobScope) => Promise<JobStarted>;
  read: (jobId: string) => Promise<JobView>;
  /** Open the job's event stream. */
  follow: (jobId: string) => EventSourceLike;
}

/** The API over `fetcher` and `openStream`: the only requests the generation panel sends. */
export function generationApi(fetcher: Fetcher, openStream: EventSourceFactory): GenerationApi {
  return {
    start: (ref, force, scope) => startGeneration(ref, force, fetcher, scope),
    read: (jobId) => readJob(jobId, fetcher),
    follow: (jobId) => openStream(jobEventsPath(jobId)),
  };
}

export const SERVER_GENERATION: GenerationApi = generationApi(
  (input, init) => fetch(input, init),
  (url) => new EventSource(url),
);
