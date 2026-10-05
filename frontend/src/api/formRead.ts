/**
 * Reading an Offer's form on Bruno's request (story 6.4): `POST /api/offers/{ref}/form/read`.
 *
 * The read opens a visible browser window on the Offer's apply URL and closes it; it is sent only
 * when Bruno presses the action, never when an Offer is selected or its Brief opened. The answer
 * is the driver's status and the Offer's field list as the server now resolves it (observed
 * when the read was stored); a status other than `ok` is still an answer, which the panel shows
 * as one line. A refusal (`form_not_readable`) is an `ApiRequestError`. Every type comes from
 * `schema.ts`; nothing here derives a field.
 */
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import { isAtsTarget } from "./offers";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type FormRead = Schemas["FormRead"];
export type DriverStatus = Schemas["DriverStatus"];
export type ReadNote = Schemas["ReadNote"];

const FORM_READ_PATH = "/api/offers/{ref}/form/read" satisfies keyof paths;

/**
 * How long the app waits for a read: the companion's own deadline is 150 s and the server's
 * client gives up at 180 s, so the answer always comes before this.
 */
export const FORM_READ_TIMEOUT_MS = 190_000;

/** Every driver status, exhaustively: a status added to the schema fails the type-check. */
export const DRIVER_STATUS_SET = {
  ok: true,
  host_refused: true,
  driver_busy: true,
  driver_unavailable: true,
  navigation_failed: true,
  window_closed: true,
  failed: true,
  deadline: true,
  page_acted: true,
  form_in_frame: true,
  no_form: true,
  job_board_refused: true,
  captcha: true,
  login_required: true,
  account_required: true,
} as const satisfies Record<DriverStatus, true>;

const NOTE_SET = {
  not_kept: true,
  redirected: true,
  store_failed: true,
  questions_changed: true,
} as const satisfies Record<ReadNote, true>;

export function formReadPath(ref: number): string {
  return FORM_READ_PATH.replace("{ref}", String(ref));
}

function isFormRead(value: unknown): value is FormRead {
  return (
    isRecord(value) &&
    typeof value["status"] === "string" &&
    Object.hasOwn(DRIVER_STATUS_SET, value["status"]) &&
    isAtsTarget(value["field_list"]) &&
    typeof value["stored"] === "boolean" &&
    (value["note"] === undefined ||
      value["note"] === null ||
      (typeof value["note"] === "string" && Object.hasOwn(NOTE_SET, value["note"]))) &&
    // A stored read shows the list it stored.
    (value["stored"] !== true ||
      (isRecord(value["field_list"]) && value["field_list"]["source"] === "observed"))
  );
}

/** Read Offer `ref`'s form: the driver's status and the field list after the read. */
export async function readForm(ref: number, fetcher: Fetcher = fetch): Promise<FormRead> {
  const data = await requestData(fetcher, formReadPath(ref), writeInit("POST"), FORM_READ_TIMEOUT_MS);
  if (!isFormRead(data)) throw unreadable();
  return data;
}
