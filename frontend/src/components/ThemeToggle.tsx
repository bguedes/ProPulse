import type { Theme } from "../api/settings";
import { THEME_LABELS, THEME_TOGGLE_NAMES } from "../copy/shell";

interface ThemeToggleProps {
  mode: Theme;
  onToggle: () => void;
}

/**
 * DAYLIGHT / LAMPLIGHT, in the data-tag style. The visible text names the current mode; the
 * accessible name repeats it, then states the action. Enter and Space work as on any button.
 */
export function ThemeToggle({ mode, onToggle }: ThemeToggleProps) {
  return (
    <button
      type="button"
      aria-label={THEME_TOGGLE_NAMES[mode]}
      onClick={onToggle}
      className="cursor-pointer rounded-none border border-rule bg-transparent px-2 py-1 font-mono text-data-tag text-text-primary uppercase"
    >
      {THEME_LABELS[mode]}
    </button>
  );
}
