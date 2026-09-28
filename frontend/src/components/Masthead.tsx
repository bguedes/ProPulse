import type { CostReading } from "../api/cost";
import type { Theme } from "../api/settings";
import { BRAND, SUBLINE } from "../copy/shell";
import { CostMeterChip } from "./CostMeterChip";
import { ThemeToggle } from "./ThemeToggle";
import { WatcherButton } from "./WatcherButton";

interface MastheadProps {
  mode: Theme;
  onToggle: () => void;
  watcherRunning: boolean;
  watcherStatus: string;
  onRunWatcher: () => void;
  cost: CostReading | null;
}

/**
 * The masthead: the brand and its mono subline, then, on the trailing edge, the polite status
 * line of a manual run, `RUN WATCHER`, the colour-mode toggle and, last, the cost meter. A 1px
 * ink rule closes it. Errors (a failed Watcher run, a colour mode not saved) are banners at the
 * top of the main pane, not here.
 */
export function Masthead({
  mode,
  onToggle,
  watcherRunning,
  watcherStatus,
  onRunWatcher,
  cost,
}: MastheadProps) {
  return (
    <header className="flex items-baseline justify-between border-b border-rule bg-surface-base px-6 pt-masthead-top pb-3">
      <div className="flex items-baseline gap-2">
        <h1 className="font-serif text-masthead text-text-primary">{BRAND}</h1>
        <span className="font-mono text-data-tag text-text-annotation uppercase">{SUBLINE}</span>
      </div>
      <div className="flex items-baseline gap-4">
        {/* Always present, so a screen reader hears each change; empty until a run starts. */}
        <p role="status" className="font-mono text-data-tag text-text-annotation">
          {watcherStatus}
        </p>
        <WatcherButton running={watcherRunning} onRun={onRunWatcher} />
        <ThemeToggle mode={mode} onToggle={onToggle} />
        <CostMeterChip reading={cost} />
      </div>
    </header>
  );
}
