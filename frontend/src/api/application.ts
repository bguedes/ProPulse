/**
 * Mark as submitted (story 3.11): `POST /api/offers/{ref}/application/mark-submitted` records
 * that Bruno submitted the Offer's Application himself. The route is the named action; its body,
 * `{package_version}`, names the frozen version he pasted (the one the Brief shows as last
 * copied), and nothing sets a status field. The server refuses it before a package is frozen
 * (`not_frozen`), when the version sent is not the latest frozen one (`package_changed`), or once the
 * Application is past `identified` and `package_ready` (`illegal_transition`), and answers the
 * new status, the status before, the frozen `package_version` recorded as submitted and when.
 *
 * The request goes through `requestData`, so the client header, the deadline and the refusals
 * behave as on every other request; the answer is checked before it is used. The call is
 * injectable (`ApplicationApi`), so a test stubs it.
 */
import { type Fetcher, isRecord, requestData, unreadable, writeInit } from "./http";
import { isPackageVersion } from "./package";
import type { components, paths } from "./schema";

type Schemas = components["schemas"];

export type MarkedSubmitted = Schemas["MarkedSubmitted"];
export type ApplicationStatus = Schemas["ApplicationStatus"];
export type BriefApplication = Schemas["BriefApplication"];
export type BriefSubmitted = Schemas["BriefSubmitted"];

const MARK_SUBMITTED_PATH = "/api/offers/{ref}/application/mark-submitted" satisfies keyof paths;

/** Every status, exhaustively: a status added to the schema fails the type-check. */
const STATUS_SET = {
  identified: true,
  package_ready: true,
  submitted_manually: true,
  silent: true,
  interview: true,
  rejected: true,
  offer_received: true,
} as const satisfies Record<ApplicationStatus, true>;

/** The statuses `mark_submitted` may start from; the server's table decides, this only hides the button. */
const MARKABLE: ReadonlySet<ApplicationStatus> = new Set<ApplicationStatus>(["identified", "package_ready"]);

export function markSubmittedPath(ref: number): string {
  return MARK_SUBMITTED_PATH.replace("{ref}", String(ref));
}

export function isApplicationStatus(value: unknown): value is ApplicationStatus {
  return typeof value === "string" && Object.hasOwn(STATUS_SET, value);
}

/** Whether an Application in `status` may be marked submitted. */
export function isMarkable(status: ApplicationStatus): boolean {
  return MARKABLE.has(status);
}

/** A timestamp the browser can read. */
function isDateTime(value: unknown): boolean {
  return typeof value === "string" && !Number.isNaN(Date.parse(value));
}

export function isBriefSubmitted(value: unknown): value is BriefSubmitted {
  return isRecord(value) && isPackageVersion(value["package_version"]) && isDateTime(value["at"]);
}

function absentOr(value: unknown, check: (present: unknown) => boolean): boolean {
  return value === undefined || value === null || check(value);
}

export function isBriefApplication(value: unknown): value is BriefApplication {
  return (
    isRecord(value) &&
    isApplicationStatus(value["status"]) &&
    absentOr(value["submitted"], isBriefSubmitted) &&
    absentOr(value["package_version"], isPackageVersion)
  );
}

export function isMarkedSubmitted(value: unknown): value is MarkedSubmitted {
  return (
    isRecord(value) &&
    value["status"] === "submitted_manually" &&
    isApplicationStatus(value["from_status"]) &&
    isPackageVersion(value["package_version"]) &&
    isDateTime(value["at"])
  );
}

/**
 * Record that Bruno submitted the frozen `version` of Offer `ref`'s package (the one he pasted),
 * and resolve with what was recorded.
 */
export async function markSubmitted(ref: number, version: number, fetcher: Fetcher = fetch): Promise<MarkedSubmitted> {
  const data = await requestData(fetcher, markSubmittedPath(ref), writeInit("POST", { package_version: version }));
  if (!isMarkedSubmitted(data)) throw unreadable();
  return data;
}

export interface ApplicationApi {
  markSubmitted: (ref: number, version: number) => Promise<MarkedSubmitted>;
}

/** The API over `fetcher`: the only request `Mark as submitted` sends. */
export function applicationApi(fetcher: Fetcher): ApplicationApi {
  return { markSubmitted: (ref, version) => markSubmitted(ref, version, fetcher) };
}

export const SERVER_APPLICATION: ApplicationApi = applicationApi((input, init) => fetch(input, init));
