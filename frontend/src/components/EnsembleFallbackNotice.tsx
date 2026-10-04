import { ENSEMBLE_FALLBACK_LABEL, ensembleFallback } from "../copy/brief";

interface EnsembleFallbackNoticeProps {
  /** Why the Ensemble gave no CV, from the Brief read; nothing is rendered without one. */
  reason: string | null | undefined;
}

/**
 * Above a baseline CV the Ensemble fell back to (story 4.3b): the Ensemble ran but gave no CV,
 * and why. Not an alert (that role is the error banner's, and the CV beneath is usable): a polite
 * status in the inline banner's shape, with a 3px ink rule, so it never reads as colour alone.
 */
export function EnsembleFallbackNotice({ reason }: EnsembleFallbackNoticeProps) {
  if (reason === null || reason === undefined || reason === "") return null;
  return (
    <div
      role="status"
      aria-label={ENSEMBLE_FALLBACK_LABEL}
      data-part="ensemble-fallback"
      className="border-l-[length:var(--spacing-banner-rule)] border-l-text-primary bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      <p className="min-w-0 break-words">{ensembleFallback(reason)}</p>
    </div>
  );
}
