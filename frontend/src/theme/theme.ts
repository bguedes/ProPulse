/**
 * The colour mode on the document: `data-theme` on `<html>`, `daylight` or `lamplight`.
 */
import type { Theme } from "../api/settings";

export const DARK_QUERY = "(prefers-color-scheme: dark)";

/** The OS preference: lamplight when the OS is dark, daylight otherwise. */
export function osTheme(): Theme {
  return window.matchMedia?.(DARK_QUERY).matches === true ? "lamplight" : "daylight";
}

/** Set the mode on the document, synchronously: the palette re-resolves on the next paint. */
export function applyTheme(mode: Theme): void {
  document.documentElement.dataset["theme"] = mode;
}

export function otherTheme(mode: Theme): Theme {
  return mode === "lamplight" ? "daylight" : "lamplight";
}

export const PENDING_ATTRIBUTE = "themePending";
/** How long the shell stays hidden, at most, while the stored mode is read. */
export const REVEAL_DEADLINE_MS = 300;

/** Show the shell: the stored mode is known, or the deadline passed. */
export function revealShell(): void {
  delete document.documentElement.dataset[PENDING_ATTRIBUTE];
}
