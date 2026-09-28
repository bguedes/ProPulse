import { RETRY } from "../copy/shell";
import { GhostButton } from "./GhostButton";

interface InlineErrorBannerProps {
  message: string;
  /** The site's natural retry; without it, the banner carries no button. */
  onRetry?: () => void;
  /** The retry's label when the site names its own action (`Check again`, `Import`). */
  retryLabel?: string;
}

/**
 * An error at the point of failure (DESIGN.md `inline-error-banner`): announced as an alert,
 * paper-aged, a 3px vermillion left border, ink serif prose, and an inline ghost-button retry.
 * Never a toast, never a modal; the rest of the surface stays usable.
 */
export function InlineErrorBanner({ message, onRetry, retryLabel = RETRY }: InlineErrorBannerProps) {
  return (
    <div
      role="alert"
      data-part="error-banner"
      className="flex items-baseline justify-between gap-4 border-l-[length:var(--spacing-banner-rule)] border-l-state-error bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      <p className="min-w-0 break-words">{message}</p>
      {onRetry === undefined ? null : <GhostButton label={retryLabel} onClick={onRetry} />}
    </div>
  );
}
