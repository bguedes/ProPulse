import type { Theme } from "../api/settings";
import { BRAND, SUBLINE } from "../copy/shell";
import { ThemeToggle } from "./ThemeToggle";
import { WatcherButton } from "./WatcherButton";

interface MastheadProps {
  mode: Theme;
  error: string | null;
  onToggle: () => void;
  watcherRunning: boolean;
  watcherError: string | null;
  watcherStatus: string;
  onRunWatcher: () => void;
}

function InlineError({ message }: { message: string }) {
  return (
    <p role="alert" className="font-mono text-section-label text-state-error">
      <span aria-hidden="true">! </span>
      {message}
    </p>
  );
}

/**
 * The masthead: the brand and its mono subline, then, on the trailing edge, the inline error
 * lines (a failed Watcher run, a colour mode not saved), the polite status line of a manual
 * run, `RUN WATCHER` and the colour-mode toggle. A 1px ink rule closes it.
 */
export function Masthead({
  mode,
  error,
  onToggle,
  watcherRunning,
  watcherError,
  watcherStatus,
  onRunWatcher,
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
        {watcherError === null ? null : <InlineError message={watcherError} />}
        {error === null ? null : <InlineError message={error} />}
        <WatcherButton running={watcherRunning} onRun={onRunWatcher} />
        <ThemeToggle mode={mode} onToggle={onToggle} />
      </div>
    </header>
  );
}
