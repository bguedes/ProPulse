/**
 * The first-run gate: `GET /api/gate`. The server decides every check (the client evaluates
 * none); this module only checks the answer's shape. A precondition or outcome this client
 * does not know makes the answer unreadable. Types come from `schema.ts` only.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type GateData = Schemas["GateData"];
export type CheckResult = Schemas["CheckResult"];
export type HostedLine = Schemas["HostedLine"];
export type FirstRun = Schemas["FirstRun"];
export type Precondition = Schemas["Precondition"];
export type CheckOutcome = Schemas["CheckOutcome"];

export const GATE_PATH = "/api/gate" satisfies keyof paths;

/** Every precondition and outcome, exhaustively: a value added to the schema fails here. */
const PRECONDITION_SET = {
  keychain: true,
  local_inference: true,
  cv_location: true,
} as const satisfies Record<Precondition, true>;
const OUTCOME_SET = { pass: true, fail: true, blocked: true } as const satisfies Record<
  CheckOutcome,
  true
>;

function member(set: object, value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(set, value);
}

function optionalText(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function isCheck(value: unknown): value is CheckResult {
  return (
    isRecord(value) &&
    member(PRECONDITION_SET, value["precondition"]) &&
    member(OUTCOME_SET, value["outcome"]) &&
    typeof value["resolved"] === "string" &&
    optionalText(value["remedy"])
  );
}

function isHosted(value: unknown): value is HostedLine {
  return (
    isRecord(value) &&
    typeof value["role"] === "string" &&
    typeof value["provider_label"] === "string" &&
    typeof value["model"] === "string" &&
    typeof value["data_policy"] === "string" &&
    typeof value["fallback"] === "boolean"
  );
}

function isFirstRun(value: unknown): value is FirstRun {
  if (!isRecord(value)) return false;
  const version = value["cv_version"];
  return (
    (version === null || (typeof version === "number" && Number.isSafeInteger(version))) &&
    typeof value["welcomed"] === "boolean"
  );
}

/** The gate report: the checks in gate order, the hosted routes and the first run. */
export async function readGate(fetcher: Fetcher = fetch): Promise<GateData> {
  const data = await requestData(fetcher, GATE_PATH, readInit());
  if (!isRecord(data) || typeof data["green"] !== "boolean") throw unreadable();
  const { checks, hosted } = data;
  const firstRun = data["first_run"];
  if (
    !Array.isArray(checks) ||
    !checks.every(isCheck) ||
    !Array.isArray(hosted) ||
    !hosted.every(isHosted) ||
    !(firstRun === null || isFirstRun(firstRun))
  ) {
    throw unreadable();
  }
  return { green: data["green"], checks, hosted, first_run: firstRun };
}
