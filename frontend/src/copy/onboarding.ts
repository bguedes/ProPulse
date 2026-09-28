/**
 * The first-run panels' and the welcome line's copy, verbatim (story 2.8). Direct, senior
 * register: no celebration, no "we", no exclamation, no emoji. The hosted-roles wording is the
 * gate page's (`propulse/api/gate_page.py`, story 2.12).
 */
import type { CvSummary } from "../api/cv";
import type { HostedLine, Precondition } from "../api/gate";

export const FIRST_RUN_TITLE = "First run";
export const FIRST_RUN_INTRO = "Three checks before the first morning list.";
/** The surface's accessible name when the first-run framing is not shown. */
export const CHECKS_LABEL = "Checks";

/** Each panel's heading, in gate order. */
export const PANEL_TITLES = {
  keychain: "Keychain",
  local_inference: "Local model",
  cv_location: "CV location",
} as const satisfies Record<Precondition, string>;

/** How a later panel names the panel it waits for. */
export const PANEL_NAMES = {
  keychain: "keychain",
  local_inference: "local model",
  cv_location: "CV location",
} as const satisfies Record<Precondition, string>;

export function waitingFor(previous: Precondition): string {
  return `Waiting for ${PANEL_NAMES[previous]}`;
}

/** The mono stamp beside a panel's heading: the state in words, never by colour alone. */
export const PANEL_STAMPS = {
  pass: "PASSED",
  fail: "NOT PASSED",
  waiting: "WAITING",
  import: "IMPORT PENDING",
} as const;

export const CHECK_AGAIN = "Check again";
export const REMEDY_LABEL = "Remedy";
/**
 * The gate could not be read at all.
 * @errorBanner
 */
export const NO_ANSWER_TITLE = "ProPulse did not answer";

export const HOSTED_TITLE = "Roles that leave the machine";
export const NO_HOSTED = "none — everything runs locally";
const FALLBACK_SUFFIX = " (fallback)";

/** `SCORER → Anthropic · claude-… (fallback)`, as the gate page writes it. */
export function hostedRoute(line: HostedLine): string {
  const suffix = line.fallback ? FALLBACK_SUFFIX : "";
  return `${line.role} → ${line.provider_label} · ${line.model}${suffix}`;
}

/** The data-policy note after the route. */
export function hostedPolicy(line: HostedLine): string {
  return ` — ${line.data_policy}`;
}

export const CV_NOT_IMPORTED = "The CV is in place and not imported yet.";
export const IMPORT = "Import";
export const IMPORTING = "Importing the CV with the local model. This can take a few minutes.";
export const CONFIRM = "Confirm";
export const DISCARD = "Discard";
export const SUMMARY_TITLE = "What the import found";

/** The parsed summary, one line per figure. */
export function summaryLines(summary: CvSummary): string[] {
  return [
    `Experiences: ${summary.experience.length}`,
    `Languages: ${summary.languages}`,
    `Claims: ${summary.claim_count}`,
    `Source coverage: ${summary.source_coverage_percent} %`,
  ];
}

/** Heads the strings an import could not trace to the CV, under its error banner. */
export const NOT_FAITHFUL_TITLE = "Not found in your CV";

export function imported(version: number): string {
  return `CV version ${version} imported`;
}

/** @errorBanner */
export function importFailed(reason: string): string {
  return `CV import failed: ${reason}`;
}

/** @errorBanner */
export function confirmFailed(reason: string): string {
  return `The CV was not stored: ${reason}`;
}

/** @errorBanner */
export function discardFailed(reason: string): string {
  return `The draft was not discarded: ${reason}`;
}

/**
 * A check turned red after onboarding: the dashboard stays, and its banner names the check and
 * its remedy. Scoring and adapting wait for the gate; everything else answers.
 * @errorBanner
 */
export function checkNotPassed(precondition: Precondition, remedy: string | null): string {
  const head = `${PANEL_TITLES[precondition]} check not passed. Scoring and adapting wait for it.`;
  const named = remedy?.trim() ?? "";
  return named === "" ? head : `${head} ${REMEDY_LABEL}: ${named}`;
}

/**
 * After onboarding, the gate could not be read: the dashboard stays and says so.
 * @errorBanner
 */
export const CHECKS_UNREAD = "ProPulse did not answer: its checks could not be read.";

export const WELCOME = "ProPulse is set up. The Watcher runs at 6am and 6pm.";
export const DISMISS = "Dismiss";
