/** The primary action's shared classes: paper text, ink on hover, square corners. */
const BASE =
  "cursor-pointer rounded-none border px-4 py-3 font-mono text-data-tag text-surface-base uppercase " +
  "hover:border-text-primary hover:bg-text-primary focus-visible:outline-offset-2 " +
  "disabled:cursor-default";
/** The primary action at rest: a vermillion fill. */
export const PRIMARY_BUTTON_CLASSES = `${BASE} border-accent-signal bg-accent-signal`;
/** The primary action once it has acted (Copy Package's `Copied`): an ink fill. */
export const PRIMARY_DONE_CLASSES = `${BASE} border-text-primary bg-text-primary`;

interface PrimaryButtonProps {
  label: string;
  onClick: () => void;
  /** An action is in flight: `aria-busy`, and the caller ignores a press meanwhile. */
  busy?: boolean;
  /** It has just acted: an ink fill in place of the vermillion. */
  done?: boolean;
  /** The `data-part` that names it for the anatomy tests. */
  part?: string;
  /** The key that presses it from anywhere, announced through `aria-keyshortcuts`. */
  keyShortcuts?: string;
  /** Disabled, for a surface whose answer is in flight (a found posting's confirmation). */
  disabled?: boolean;
  /** An accessible name that starts with `label` and adds what the label cannot show (a cost). */
  accessibleName?: string;
}

/**
 * The one primary action of a surface (DESIGN.md: Copy Package, and the confirmation of a found
 * posting): paper text on vermillion, ink on hover, square corners, the focus outline offset
 * outside the fill so it shows. A native button: while its action is in flight it is
 * `aria-busy` and the caller ignores a press; Copy Package is never `disabled`, a found
 * posting's confirmation is while an answer is in flight.
 */
export function PrimaryButton({
  label,
  onClick,
  busy = false,
  done = false,
  part,
  keyShortcuts,
  disabled = false,
  accessibleName,
}: PrimaryButtonProps) {
  return (
    <button
      type="button"
      data-part={part}
      aria-busy={busy ? true : undefined}
      aria-label={accessibleName}
      aria-keyshortcuts={keyShortcuts}
      onClick={onClick}
      disabled={disabled}
      className={done ? PRIMARY_DONE_CLASSES : PRIMARY_BUTTON_CLASSES}
    >
      {label}
    </button>
  );
}
