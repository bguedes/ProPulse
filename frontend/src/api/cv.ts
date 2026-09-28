/**
 * The CV import, from the first-run panel: `POST /api/cv/import` (import and hold a draft),
 * `POST /api/cv/import/{draft_id}/confirm` (store it) and `DELETE /api/cv/import/{draft_id}`
 * (drop it). Each sends the app's client header; the server checks it is same-origin. No file
 * is uploaded: the server reads the CV where Bruno dropped it. Types come from `schema.ts`.
 */
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type DraftStarted = Schemas["DraftStarted"];
export type CvSummary = Schemas["CvSummary"];
export type ConfirmResult = Schemas["ConfirmResult"];

export const CV_IMPORT_PATH = "/api/cv/import" satisfies keyof paths;
/** The import calls the local model twice: it may take minutes, never this long. */
export const CV_IMPORT_TIMEOUT_MS = 30 * 60 * 1000;

function draftPath(draftId: string): string {
  return `${CV_IMPORT_PATH}/${encodeURIComponent(draftId)}`;
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isSummary(value: unknown): value is CvSummary {
  return (
    isRecord(value) &&
    Array.isArray(value["experience"]) &&
    isCount(value["languages"]) &&
    isCount(value["claim_count"]) &&
    isCount(value["source_coverage_percent"])
  );
}

/** Import the CV at the configured location; resolves with the held draft and its summary. */
export async function startImport(fetcher: Fetcher = fetch): Promise<DraftStarted> {
  const data = await requestData(
    fetcher,
    CV_IMPORT_PATH,
    writeInit("POST"),
    CV_IMPORT_TIMEOUT_MS,
  );
  if (!isRecord(data) || typeof data["draft_id"] !== "string" || !isSummary(data["summary"])) {
    throw unreadable();
  }
  return { draft_id: data["draft_id"], summary: data["summary"] };
}

/** Store the held draft as a CV version; resolves with what the confirmation did. */
export async function confirmImport(
  draftId: string,
  fetcher: Fetcher = fetch,
): Promise<ConfirmResult> {
  const data = await requestData(fetcher, `${draftPath(draftId)}/confirm`, writeInit("POST"));
  if (!isRecord(data) || !isCount(data["version"])) throw unreadable();
  return data as ConfirmResult;
}

/** Drop the held draft. */
export async function discardImport(draftId: string, fetcher: Fetcher = fetch): Promise<void> {
  await requestData(fetcher, draftPath(draftId), writeInit("DELETE"));
}
