import {
  CONFIRM,
  CV_NOT_IMPORTED,
  DISCARD,
  IMPORT,
  imported,
  IMPORTING,
  SUMMARY_TITLE,
  summaryLines,
} from "../copy/onboarding";
import type { CvImport } from "../onboarding/useOnboarding";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

interface OnboardingCvImportProps {
  cv: CvImport;
}

/**
 * The CV panel's import: `Import` reads the CV where Bruno dropped it (no upload); the parsed
 * summary follows, with `Confirm` (store the version) and `Discard` (drop the draft). A failure
 * is an error banner, here, and the panel stays actionable. A failed import (or a draft the
 * server lost) puts `Import` in the banner as its retry, in place of the plain button; a failed
 * confirm or discard keeps the draft's own buttons beside the banner, which retry it.
 */
export function OnboardingCvImport({ cv }: OnboardingCvImportProps) {
  const { state, error } = cv;
  const held = state.kind === "draft" || state.kind === "confirming" || state.kind === "discarding";
  const busy = state.kind === "confirming" || state.kind === "discarding";
  const retriesImport = error !== null && state.kind === "idle";
  return (
    <div className="mt-3 max-w-[var(--spacing-measure)]">
      {state.kind === "confirmed" ? (
        <p role="status" className="font-mono text-masthead-meta text-text-primary">
          {imported(state.version)}
        </p>
      ) : null}
      {state.kind === "idle" || state.kind === "importing" ? (
        <>
          <p className="font-serif text-body-prose text-text-primary">{CV_NOT_IMPORTED}</p>
          <div className="mt-2 flex items-baseline gap-4">
            {retriesImport ? null : (
              <GhostButton label={IMPORT} onClick={cv.start} disabled={state.kind === "importing"} />
            )}
            <p role="status" className="font-mono text-masthead-meta text-text-annotation">
              {state.kind === "importing" ? IMPORTING : ""}
            </p>
          </div>
        </>
      ) : null}
      {held ? (
        <section aria-label={SUMMARY_TITLE}>
          <h4 className="font-mono text-section-label text-text-annotation uppercase">
            {SUMMARY_TITLE}
          </h4>
          <ul className="mt-1 font-mono text-masthead-meta text-text-primary">
            {summaryLines(state.draft.summary).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <div className="mt-3 flex gap-2">
            <GhostButton label={CONFIRM} onClick={cv.confirm} disabled={busy} />
            <GhostButton label={DISCARD} onClick={cv.discard} disabled={busy} />
          </div>
        </section>
      ) : null}
      {error === null ? null : (
        <div className="mt-2">
          {retriesImport ? (
            <InlineErrorBanner message={error} onRetry={cv.start} retryLabel={IMPORT} />
          ) : (
            <InlineErrorBanner message={error} />
          )}
        </div>
      )}
    </div>
  );
}
