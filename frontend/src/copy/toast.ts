/**
 * The toast's reserved copy (EXPERIENCE.md, Success): the only strings a toast may carry.
 * Successes only; an error is never a toast. There is no free-text toast: beside the reserved
 * strings, a toast is one of the typed variants built here: Copy Package's, which carries the
 * CV's host path, and the Judge override's three (story 4.5): a choice over the Judge's pick, a
 * return to it, and a choice not recorded once the overlay it was made in has closed (the only
 * error a toast carries, since no banner is left to say it).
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

/** The Judge override's toast (story 4.5): Bruno chose `chosen` over the Judge's `judge`. */
export interface JudgeOverriddenToast {
  kind: "judge-overridden";
  /** The chosen adapter's short name (`recruiter`). */
  chosen: string;
  /** The Judge's pick's short name (`ATS`). */
  judge: string;
}

/** Back to the Judge's pick (story 4.5): `judge` is its short name (`ATS`). */
export interface JudgeRestoredToast {
  kind: "judge-restored";
  judge: string;
}

/** A choice not recorded after its overlay closed (story 4.5): the reason, as the banner says it. */
export interface OverrideNotRecordedToast {
  kind: "override-not-recorded";
  reason: string;
}

/** A toast's message: a reserved string or one of the typed variants, and nothing else. */
export type ToastMessage =
  | ToastCopy
  | PackageCopiedToast
  | JudgeOverriddenToast
  | JudgeRestoredToast
  | OverrideNotRecordedToast;

/** The return's toast line: `Back to the Judge's pick: ATS.` */
export function judgeRestored(judge: string): string {
  return `Back to the Judge's pick: ${judge}.`;
}

/**
 * The toast line of a choice not recorded after its overlay closed.
 * @errorBanner
 */
export function overrideNotRecordedToast(reason: string): string {
  return `Choice not recorded: ${reason}`;
}

/** The override's toast line: `You chose recruiter over the Judge's ATS.` */
export function judgeOverridden(chosen: string, judge: string): string {
  return `You chose ${chosen} over the Judge's ${judge}.`;
}

/** The lead of Copy Package's toast, before the host path. */
export const PACKAGE_COPIED_LEAD = "Copied to clipboard. CV exported to ";

/** Copy Package's toast line: `Copied to clipboard. CV exported to <hostPath>`. */
export function packageCopied(hostPath: string): string {
  return `${PACKAGE_COPIED_LEAD}${hostPath}`;
}

/** The line a toast shows. */
export function toastText(message: ToastMessage): string {
  if (typeof message === "string") return message;
  switch (message.kind) {
    case "package-copied":
      return packageCopied(message.hostPath);
    case "judge-overridden":
      return judgeOverridden(message.chosen, message.judge);
    case "judge-restored":
      return judgeRestored(message.judge);
    case "override-not-recorded":
      return overrideNotRecordedToast(message.reason);
  }
}
