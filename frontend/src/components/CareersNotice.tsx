import type { CareersDegraded } from "../api/watcher";
import { CAREERS_NOTICE_LABEL, careersChanged } from "../copy/offers";

interface CareersNoticeProps {
  /** The employers' careers sources found changed; nothing is rendered when empty. */
  degraded: readonly CareersDegraded[];
}

/**
 * The morning list's one notice of careers sites whose reader broke (story 8.5): each degraded
 * employer and source in plain words, with its cause and the day it began, until a later read
 * finds it well. Not an
 * alert (that role is the error banner's): a polite status in the inline banner's shape, with a
 * 3px ink rule, so it never reads as colour alone.
 */
export function CareersNotice({ degraded }: CareersNoticeProps) {
  if (degraded.length === 0) return null;
  return (
    <div
      role="status"
      aria-label={CAREERS_NOTICE_LABEL}
      data-part="careers-notice"
      className="border-l-[length:var(--spacing-banner-rule)] border-l-text-primary bg-surface-card px-4 py-3 font-serif text-body-prose text-text-primary"
    >
      <ul className="flex flex-col gap-1">
        {degraded.map((entry) => (
          <li key={`${entry.employer}\u0000${entry.source}`} className="min-w-0 break-words">
            {careersChanged(entry)}
          </li>
        ))}
      </ul>
    </div>
  );
}
