/**
 * The morning list's copy, verbatim. Direct, senior register: no celebration, no "we", no
 * exclamation, no progress theatre.
 */
import type { Hydration } from "../api/offers";

export const RAIL_TITLE = "Watched offers";
export const LISTBOX_LABEL = "Offers";
export const SEP = "·";

export function railCount(count: number): string {
  return `${count} · sorted by score`;
}

/** `№ 041`: the display number, zero-padded to three digits. */
export function fileNumber(displayNo: number): string {
  return `№ ${String(displayNo).padStart(3, "0")}`;
}

export const SCORE_CAPTION = "rel.";
export const UNSCORED_MARK = "—";
export const DREAM_TAG = "dream file";
export const AGING_TAG = "aging";

/** How a source reads on screen; an unknown source reads as stored. */
export function sourceLabel(source: string): string {
  if (source === "linkedin") return "LinkedIn";
  return source;
}

export const HYDRATION_LABELS = {
  snippet_only: "snippet only",
  driven: "full text, driven",
  pasted: "full text, pasted",
} as const satisfies Record<Hydration, string>;

/** The spoken score of a row: `Score 94 out of 100`, or `not scored yet`. */
export function spokenScore(score: number | null | undefined): string {
  return score === null || score === undefined ? "not scored yet" : `Score ${score} out of 100`;
}

/**
 * A row's accessible name: `File № 041, <company>, <role>, seen <age>, Score N out of 100`,
 * then its tags (dream file, aging), which the row otherwise shows only visually.
 */
export function rowName(parts: {
  displayNo: number;
  company: string;
  title: string;
  ageLabel: string;
  score: number | null | undefined;
  isDream: boolean;
  isAging: boolean;
}): string {
  const tags = [parts.isDream ? DREAM_TAG : null, parts.isAging ? AGING_TAG : null].filter(
    (tag): tag is string => tag !== null,
  );
  return [
    fileLine(parts.displayNo),
    parts.company,
    parts.title,
    `seen ${parts.ageLabel}`,
    spokenScore(parts.score),
    ...tags,
  ].join(", ");
}

// ------------------------------------------------------------------------------ the detail
export function fileLine(displayNo: number): string {
  return `File ${fileNumber(displayNo)}`;
}

export function relevance(score: number | null | undefined): string {
  return score === null || score === undefined ? "Relevance not scored yet" : `Relevance ${score} / 100`;
}

/** The dream button: a white or black small star, text glyphs, never an emoji. */
export const DREAM_OFF = "⭒ Dream file";
export const DREAM_ON = "⭑ Dream file";
/** The button's accessible name; `aria-pressed` states whether the Offer is filed. */
export const DREAM_BUTTON_NAME = "Dream file";
export const SECTION_RATIONALE = "Fit rationale";
export const SECTION_MATCHED = "Matched";
export const SECTION_MISSED = "Missed";
export const SECTION_SNIPPET = "Snippet";
export const SECTION_LISTING = "Listing URL";
export const NONE_LISTED = "none";

// ------------------------------------------------------------------------ errors and state
/** @errorBanner */
export function offersNotLoaded(reason: string): string {
  return `Offers not loaded: ${reason}.`;
}

/** @errorBanner */
export function offerNotLoaded(reason: string): string {
  return `Offer not loaded: ${reason}.`;
}

/** @errorBanner */
export function dreamNotSaved(reason: string): string {
  return `Dream file not saved: ${reason}.`;
}

export const RUN_WATCHER = "RUN WATCHER";
export const RUN_WATCHER_NAME = "Run the Watcher now";

/** @errorBanner */
export function watcherNotRun(reason: string): string {
  return `Watcher not run: ${reason}.`;
}

/**
 * A run that finished but not `ok`: its remedy.
 * @errorBanner
 */
export function watcherRemedy(remedy: string): string {
  return `Watcher: ${remedy}.`;
}

/**
 * A run that finished but not `ok`, and named no remedy.
 * @errorBanner
 */
export function watcherEnded(status: string): string {
  return `Watcher: the run ended ${status}; check the app's output.`;
}

/** The polite status line of a manual run. */
export const WATCHER_RUNNING = "Watcher running…";
export const WATCHER_FINISHED = "Watcher finished.";

export const EMPTY_QUEUE = "No fresh Offers this morning. Watcher runs at 6am and 6pm.";

export function lastRun(when: string | null): string {
  return `Last run: ${when ?? "never"}`;
}
