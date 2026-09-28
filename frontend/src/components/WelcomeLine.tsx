import { DISMISS, WELCOME } from "../copy/onboarding";
import { GhostButton } from "./GhostButton";

interface WelcomeLineProps {
  onDismiss: () => void;
}

/**
 * The one-time welcome line at the top of the main pane, in the Restore Banner style: a 2px
 * vermillion left border, mono, and a `Dismiss` ghost button.
 */
export function WelcomeLine({ onDismiss }: WelcomeLineProps) {
  return (
    <div
      className="mx-6 mt-5 flex items-baseline justify-between gap-4 border-l-2 border-accent-signal py-2 pr-2 pl-4 font-mono text-masthead-meta text-text-primary"
    >
      <p role="status">{WELCOME}</p>
      <GhostButton label={DISMISS} onClick={onDismiss} />
    </div>
  );
}
