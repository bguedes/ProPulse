/**
 * The toast's reserved copy (EXPERIENCE.md, Success): the only strings a toast may carry.
 * Successes only; an error is never a toast. There is no free-text toast.
 */
export const TOAST_COPY = [
  "Copied to clipboard",
  "Package exported",
  "Judge inspection saved",
  "Override recorded",
  "Restored",
] as const;

/** A toast's message: one of the reserved strings, and nothing else. */
export type ToastMessage = (typeof TOAST_COPY)[number];
