import { CHROME_HIDDEN_LABEL, chromeHiddenLine } from "../copy/offers";

interface ChromeHiddenNoticeProps {
  /** How many Offers are hidden as lines of a digest's layout; nothing is rendered at 0. */
  count: number;
}

/**
 * The morning list's one plain line about Offers hidden as lines of a job-alert digest's layout
 * (quick fix QF-1): how many, and the commands that list them and show one again. A polite
 * status in the inline banner's shape, never colour alone.
 */
export function ChromeHiddenNotice({ count }: ChromeHiddenNoticeProps) {
  if (count <= 0) return null;
  return (
    <p
      role="status"
      aria-label={CHROME_HIDDEN_LABEL}
      data-part="chrome-hidden-notice"
      className="border-l-[length:var(--spacing-banner-rule)] border-l-text-primary bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      {chromeHiddenLine(count)}
    </p>
  );
}
