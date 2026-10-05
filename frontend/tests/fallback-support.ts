/** Story 6.6's test fixtures: the server's banners as the wire carries them, and outcomes. */
import { DRIVER_STATUS_SET, type FallbackBanner } from "../src/api/formRead";
import type { PrefillOutcome } from "../src/api/prefill";
import type { CopyPackage } from "../src/components/CopyPackageButton";
import type { FallbackStatus } from "../src/copy/fallback";

export const APPLY = "https://job-boards.greenhouse.io/acme/jobs/42";
export const HOST = "job-boards.greenhouse.io";

export const STATUSES = (Object.keys(DRIVER_STATUS_SET) as (keyof typeof DRIVER_STATUS_SET)[]).filter(
  (status): status is FallbackStatus => status !== "ok",
);

/** The server's classification (`FALLBACK_BANNERS`), as the wire carries it. */
export const SERVER_BANNERS: Record<FallbackStatus, FallbackBanner> = {
  page_acted: { kind: "danger", retry: false, open_page: true },
  driver_unavailable: { kind: "transient", retry: true, open_page: true },
  driver_busy: { kind: "transient", retry: true, open_page: true },
  window_closed: { kind: "transient", retry: true, open_page: true },
  navigation_failed: { kind: "transient", retry: true, open_page: true },
  deadline: { kind: "transient", retry: true, open_page: true },
  failed: { kind: "transient", retry: true, open_page: true },
  captcha: { kind: "wall", retry: false, open_page: true },
  login_required: { kind: "wall", retry: false, open_page: true },
  account_required: { kind: "wall", retry: false, open_page: true },
  form_in_frame: { kind: "refusal", retry: false, open_page: true },
  no_form: { kind: "refusal", retry: false, open_page: true },
  host_refused: { kind: "refusal", retry: false, open_page: true },
  job_board_refused: { kind: "refusal", retry: false, open_page: true },
};

/** The statuses whose sentence names the employer page's host. */
export const NAMES_HOST: ReadonlySet<FallbackStatus> = new Set([
  "login_required",
  "account_required",
  "captcha",
  "host_refused",
]);

export function refusedAs(status: FallbackStatus): string | null {
  return status === "job_board_refused" ? "linkedin.com" : null;
}

export function fakeCopy(changes: Partial<CopyPackage> = {}): CopyPackage & { presses: number } {
  const copy = {
    presses: 0,
    press: () => {
      copy.presses += 1;
    },
    retry: () => undefined,
    busy: false,
    copied: false,
    error: null,
    version: null,
    stale: false,
    dismiss: () => undefined,
    ...changes,
  };
  return copy;
}

/** A stopped pre-fill: one field typed, two never reached, one skipped, as the server answers. */
export function stopped(status: FallbackStatus, changes: Partial<PrefillOutcome> = {}): PrefillOutcome {
  const base: PrefillOutcome = {
    application_id: "01900000-0000-7000-8000-00000000000a",
    package_version: 1,
    status,
    filled: [{ reference: "input|id|first", label: "First name", kind: "text" }],
    declined: [],
    skipped: [{ label: "Salary expectation", reference: "input|id|salary", reason: "no_value" }],
    not_attempted: [
      { label: "Email", reference: "input|id|email" },
      { label: "Resume/CV *", reference: "input|id|resume" },
    ],
    submit_controls: [],
    submit_controls_truncated: false,
    page_actions: status === "page_acted" ? [{ kind: "request", method: "POST", host: HOST }] : [],
    wall_markers: status === "login_required" ? ["password_field"] : [],
    refused_as: refusedAs(status),
    remedy_code: status === "driver_unavailable" ? "browser_missing" : null,
    handed_over: false,
    at: "2026-10-05T08:00:00.000Z",
    banner: SERVER_BANNERS[status],
    empty_count: 0,
  };
  const merged = { ...base, ...changes };
  const empty =
    (merged.declined ?? []).length + (merged.skipped ?? []).length + (merged.not_attempted ?? []).length;
  return { ...merged, empty_count: changes.empty_count ?? empty };
}
