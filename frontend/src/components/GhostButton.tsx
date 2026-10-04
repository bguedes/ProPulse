import type { Ref } from "react";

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
  /** The accessible name, when the visible label alone is ambiguous (a `Copy` per row). */
  name?: string | undefined;
  /** The id of the text that describes the button, read on keyboard focus. */
  describedBy?: string | undefined;
  /** The button element, for a caller that returns focus to it (the deliberation overlay's opener). */
  buttonRef?: Ref<HTMLButtonElement> | undefined;
  /** The key that presses it from anywhere, announced through `aria-keyshortcuts`. */
  keyShortcuts?: string | undefined;
  /** The `data-part` that names it for the tests. */
  part?: string | undefined;
  /** A toggle's state, announced through `aria-pressed`; absent for a plain action. */
  pressed?: boolean | undefined;
}

/**
 * The secondary action of every surface (DESIGN.md `ghost-button`): transparent, a 1px ink
 * border, sharp corners, mono data-tag type in uppercase tracked 0.15em, padding 12px 16px.
 * Hover inverts it (ink fill, paper text); a disabled button does not invert. Keyboard focus is
 * the global 2px outline, and Enter or Space act as on any button.
 */
export function GhostButton({
  label,
  onClick,
  disabled = false,
  name,
  describedBy,
  buttonRef,
  keyShortcuts,
  part,
  pressed,
}: GhostButtonProps) {
  return (
    <button
      ref={buttonRef}
      type="button"
      data-part={part}
      aria-keyshortcuts={keyShortcuts}
      aria-pressed={pressed}
      onClick={onClick}
      disabled={disabled}
      aria-label={name}
      aria-describedby={describedBy}
      className={GHOST_BUTTON_CLASSES}
    >
      {label}
    </button>
  );
}
