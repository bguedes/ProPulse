/**
 * The Watcher: `POST /api/watcher/run` (a manual run) and `GET /api/watcher` (its state).
 * Types come from `schema.ts` only; a status or state this client does not know makes the
 * answer unreadable. The state lists the employers' careers sources found changed (story 8.5).
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type WatcherRun = Schemas["WatcherRunReport"];
export type WatcherState = Schemas["WatcherStateReport"];
export type CareersDegraded = Schemas["CareersDegraded"];
export type CareersSource = Schemas["CareersSource"];

export const WATCHER_PATH = "/api/watcher" satisfies keyof paths;
export const WATCHER_RUN_PATH = "/api/watcher/run" satisfies keyof paths;
/** A manual run reads the mailbox synchronously: it may take minutes, never this long. */
export const WATCHER_RUN_TIMEOUT_MS = 15 * 60 * 1000;

/** Every status and Source state, exhaustively: a value added to the schema fails here. */
const STATUS_SET = {
  ok: true,
  unconfigured: true,
  degraded_unreachable: true,
  degraded_auth: true,
  degraded_config: true,
  format_changed: true,
  failed: true,
  interrupted: true,
} as const satisfies Record<Schemas["WatcherStatus"], true>;
const CAREERS_SOURCE_SET = {
  sitemap: true,
  board: true,
  cxs: true,
  detail: true,
} as const satisfies Record<Schemas["CareersSource"], true>;
const SOURCE_STATE_SET = {
  never_run: true,
  ok: true,
  unconfigured: true,
  degraded: true,
  format_changed: true,
} as const satisfies Record<Schemas["SourceState"], true>;

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function isRun(value: unknown): value is WatcherRun {
  return (
    isRecord(value) &&
    member(STATUS_SET, value["status"]) &&
    typeof value["finished_at"] === "string" &&
    (value["remedy"] === null || typeof value["remedy"] === "string")
  );
}

function isDegraded(value: unknown): value is CareersDegraded {
  return (
    isRecord(value) &&
    typeof value["employer"] === "string" &&
    member(CAREERS_SOURCE_SET, value["source"]) &&
    typeof value["cause"] === "string" &&
    typeof value["since"] === "string"
  );
}

/** Run the Watcher now; resolves with the run once it finished. */
export async function runWatcher(fetcher: Fetcher = fetch): Promise<WatcherRun> {
  const data = await requestData(
    fetcher,
    WATCHER_RUN_PATH,
    writeInit("POST"),
    WATCHER_RUN_TIMEOUT_MS,
  );
  if (!isRun(data)) throw unreadable();
  return data;
}

/** The Source state, the last run and the careers sources found changed. */
export async function readWatcher(fetcher: Fetcher = fetch): Promise<WatcherState> {
  const data = await requestData(fetcher, WATCHER_PATH, readInit());
  if (!isRecord(data) || !member(SOURCE_STATE_SET, data["source_state"])) throw unreadable();
  const last = data["last_run"];
  if (last !== null && !isRun(last)) throw unreadable();
  const degraded = data["careers_degraded"] ?? [];
  if (!Array.isArray(degraded) || !degraded.every(isDegraded)) throw unreadable();
  return { ...(data as WatcherState), careers_degraded: degraded };
}
