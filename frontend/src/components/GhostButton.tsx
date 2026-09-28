/** The ghost button's classes (DESIGN.md `ghost-button`), exported for the anatomy test. */
export const GHOST_BUTTON_CLASSES =
  "cursor-pointer rounded-none border border-rule bg-transparent px-4 py-3 font-mono " +
  "text-data-tag text-text-primary uppercase hover:bg-text-primary hover:text-surface-base " +
  "disabled:cursor-default disabled:text-text-annotation disabled:hover:bg-transparent " +
  "disabled:hover:text-text-annotation";

interface GhostButtonProps {
  label: string;
  onClick: () => void;
  disabled?: boolean;
}

/**
 * The secondary action of every surface (DESIGN.md `ghost-button`): transparent, a 1px ink
 * border, sharp corners, mono data-tag type in uppercase tracked 0.15em, padding 12px 16px.
 * Hover inverts it (ink fill, paper text); a disabled button does not invert. Keyboard focus is
 * the global 2px outline, and Enter or Space act as on any button.
 */
export function GhostButton({ label, onClick, disabled = false }: GhostButtonProps) {
  return (
    <button type="button" onClick={onClick} disabled={disabled} className={GHOST_BUTTON_CLASSES}>
      {label}
    </button>
  );
}
