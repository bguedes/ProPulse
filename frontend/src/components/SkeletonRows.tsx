export const SKELETON_ROWS = 5;

const ROWS = Array.from({ length: SKELETON_ROWS }, (_, index) => index);

/**
 * Five static rows with the OfferRow's geometry, in surface-card blocks, while a manual Watcher
 * run is in flight. No animation, no dots, no progress bar.
 */
export function SkeletonRows() {
  return (
    <div aria-hidden="true" data-testid="skeleton-rows">
      {ROWS.map((row) => (
        <div
          key={row}
          data-skeleton-row=""
          className="grid grid-cols-[var(--spacing-tab)_1fr_auto] border-b border-rule-faint py-row-y pr-5 pl-2"
        >
          <div className="pt-1 pr-2">
            <div className="ml-auto h-3 w-6 bg-surface-card" />
            <div className="mt-1 ml-auto h-3 w-4 bg-surface-card" />
          </div>
          <div className="min-w-0">
            <div className="h-4 w-1/2 bg-surface-card" />
            <div className="mt-1 h-4 w-3/4 bg-surface-card" />
            <div className="mt-1 h-3 w-2/3 bg-surface-card" />
          </div>
          <div className="h-6 w-6 bg-surface-card" />
        </div>
      ))}
    </div>
  );
}
