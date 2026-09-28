/**
 * The shell's copy, verbatim. Direct, senior register: no celebration, no "we", no exclamation.
 */
import type { Theme } from "../api/settings";

export const BRAND = "ProPulse";
export const SUBLINE = "case files · vol. iv · fw 2026";
/** The rail landmark; its listbox is `LISTBOX_LABEL`, so the two names never collide. */
export const RAIL_LABEL = "Offer rail";
export const RESIZE_MESSAGE =
  "ProPulse requires a viewport of at least 1280×800. Please resize your window.";

/** The toggle's visible text: the current mode. */
export const THEME_LABELS = {
  daylight: "DAYLIGHT",
  lamplight: "LAMPLIGHT",
} as const satisfies Record<Theme, string>;

/** The toggle's accessible name: the visible text, then the action it performs. */
export const THEME_TOGGLE_NAMES = {
  daylight: "Daylight — switch to Lamplight",
  lamplight: "Lamplight — switch to Daylight",
} as const satisfies Record<Theme, string>;

/** Why a request to the app failed, when it gave no reason of its own. */
export const NO_ANSWER = "the app did not answer";
export const NO_ANSWER_IN_TIME = "the app did not answer in time";
export const UNREADABLE = "the app's answer could not be read";

/** The inline retry of an error banner, unless the site names its own action. */
export const RETRY = "Retry";

/**
 * The error banner when a colour-mode pick could not be stored.
 * @errorBanner
 */
export function themeNotSaved(reason: string): string {
  return `Colour mode not saved: ${reason}. It holds until the page is reloaded.`;
}
