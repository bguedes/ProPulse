import type { Theme } from "../api/settings";
import { BRAND, SUBLINE } from "../copy/shell";
import { ThemeToggle } from "./ThemeToggle";

interface MastheadProps {
  mode: Theme;
  error: string | null;
  onToggle: () => void;
}

/**
 * The masthead: the brand and its mono subline, then, on the trailing edge, the inline error
 * line (when a save failed) and the colour-mode toggle. A 1px ink rule closes it.
 */
export function Masthead({ mode, error, onToggle }: MastheadProps) {
  return (
    <header className="flex items-baseline justify-between border-b border-rule bg-surface-base px-6 pt-masthead-top pb-3">
      <div className="flex items-baseline gap-2">
        <h1 className="font-serif text-masthead text-text-primary">{BRAND}</h1>
        <span className="font-mono text-data-tag text-text-annotation uppercase">{SUBLINE}</span>
      </div>
      <div className="flex items-baseline gap-4">
        {error === null ? null : (
          <p role="alert" className="font-mono text-section-label text-state-error">
            <span aria-hidden="true">! </span>
            {error}
          </p>
        )}
        <ThemeToggle mode={mode} onToggle={onToggle} />
      </div>
    </header>
  );
}
