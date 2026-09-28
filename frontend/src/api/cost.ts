/**
 * The cost meter's read: `GET /api/cost`. The state is the server's (AD-17); money stays in
 * integer micro-euros until the chip formats it. A state this client does not know, or an
 * amount that is not a non-negative integer, makes the answer unreadable.
 */
import { type Fetcher, isRecord, readInit, requestData, unreadable } from "./http";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type CostReading = Schemas["CostReading"];
export type MeterState = Schemas["MeterState"];

export const COST_PATH = "/api/cost" satisfies keyof paths;

/** Every meter state, exhaustively: a state added to the schema fails the type-check here. */
const STATE_SET = {
  ok: true,
  approaching: true,
  at_cap: true,
  blocked: true,
} as const satisfies Record<MeterState, true>;

function isState(value: unknown): value is MeterState {
  return typeof value === "string" && Object.hasOwn(STATE_SET, value);
}

function isAmount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

/** The month's spend, the cap and the meter state. */
export async function readCost(fetcher: Fetcher = fetch): Promise<CostReading> {
  const data = await requestData(fetcher, COST_PATH, readInit());
  if (
    !isRecord(data) ||
    typeof data["month"] !== "string" ||
    !isAmount(data["spent_micro_eur"]) ||
    !isAmount(data["cap_micro_eur"]) ||
    !isState(data["state"])
  ) {
    throw unreadable();
  }
  return {
    month: data["month"],
    spent_micro_eur: data["spent_micro_eur"],
    cap_micro_eur: data["cap_micro_eur"],
    state: data["state"],
  };
}
