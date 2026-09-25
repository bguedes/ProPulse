import { EMPTY_QUEUE, lastRun } from "../copy/offers";
import type { LastRun } from "../offers/useMorningList";
import { parisTime } from "../offers/parisTime";

interface EmptyStateProps {
  lastRun: LastRun;
}

/** The last-run line's time: `null` (never), a Paris time, or `undefined` (omit the line). */
function shown(finished: LastRun): string | null | undefined {
  if (finished === undefined || finished === null) return finished;
  return parisTime(finished) ?? undefined;
}

/**
 * The main pane when the queue is empty: the serif line, then the last run in Europe/Paris.
 * Only a known absence of runs reads `never`; an unknown or unreadable time omits the line.
 * No call to action.
 */
export function EmptyState({ lastRun: finished }: EmptyStateProps) {
  const when = shown(finished);
  return (
    <div className="px-6 pt-5">
      <p className="font-serif text-body-prose text-text-primary">{EMPTY_QUEUE}</p>
      {when === undefined ? null : (
        <p className="mt-2 font-mono text-masthead-meta text-text-annotation">{lastRun(when)}</p>
      )}
    </div>
  );
}
