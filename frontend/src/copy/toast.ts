/**
 * The toast's reserved copy (EXPERIENCE.md, Success): the only strings a toast may carry.
 * Successes only; an error is never a toast. There is no free-text toast: beside the reserved
 * strings, a toast is one typed variant, Copy Package's, which carries the CV's host path and
 * whose line is built here.
 */
export const TOAST_COPY = [
  "Copied to clipboard",
  "Package exported",
  "Judge inspection saved",
  "Override recorded",
  "Restored",
] as const;

/** One of the reserved strings. */
export type ToastCopy = (typeof TOAST_COPY)[number];

/** Copy Package's toast (story 3.10B): the block is in the clipboard, the CV on the host. */
export interface PackageCopiedToast {
  kind: "package-copied";
  /** The frozen version's `.docx`, on the host, as the server named it. */
  hostPath: string;
}

/** A toast's message: a reserved string or the typed Copy Package variant, and nothing else. */
export type ToastMessage = ToastCopy | PackageCopiedToast;

/** The lead of Copy Package's toast, before the host path. */
export const PACKAGE_COPIED_LEAD = "Copied to clipboard. CV exported to ";

/** Copy Package's toast line: `Copied to clipboard. CV exported to <hostPath>`. */
export function packageCopied(hostPath: string): string {
  return `${PACKAGE_COPIED_LEAD}${hostPath}`;
}

/** The line a toast shows. */
export function toastText(message: ToastMessage): string {
  return typeof message === "string" ? message : packageCopied(message.hostPath);
}
