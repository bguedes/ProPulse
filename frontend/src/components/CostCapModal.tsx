import { type KeyboardEvent as ReactKeyboardEvent, useEffect, useId, useRef } from "react";

import type { CostReading } from "../api/cost";
import { CAP_TITLE, capBody, DISMISS, formatEur, NO_AMOUNT } from "../copy/cost";
import { holdChords } from "../keyboard/chords";
import { useEscape } from "../keyboard/useEscape";
import { GhostButton } from "./GhostButton";

interface CostCapModalProps {
  reading: CostReading | null;
  onDismiss: () => void;
}

const FOCUSABLE = "button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])";

/**
 * The cost cap modal, the only modal in the app: it opens when a request is refused by the
 * monthly cost cap. Paper background, a 2px accent border, 480px at most, no overlay and no
 * dimming behind it. Focus moves into it and Tab stays inside; Esc (its layer of the Escape
 * stack) or `Dismiss` closes it and returns focus to the element that had it; focus moved
 * outside by a click is taken back. While it is open, no chord acts. Mounted only while open.
 */
export function CostCapModal({ reading, onDismiss }: CostCapModalProps) {
  const titleId = useId();
  const bodyId = useId();
  const dialog = useRef<HTMLDivElement>(null);
  useEscape(onDismiss, true, true);

  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.focus();
    const release = holdChords();
    // No overlay stops a click behind the dialog: focus that lands outside is taken back.
    const onFocusIn = (event: FocusEvent) => {
      const box = dialog.current;
      if (box !== null && event.target instanceof Node && !box.contains(event.target)) box.focus();
    };
    document.addEventListener("focusin", onFocusIn);
    return () => {
      release();
      document.removeEventListener("focusin", onFocusIn);
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  /** Keep Tab inside: past the last control back to the first, and the reverse. */
  const trap = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Tab" || dialog.current === null) return;
    const controls = [...dialog.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = controls[0];
    const last = controls[controls.length - 1];
    if (first === undefined || last === undefined) {
      event.preventDefault();
      return;
    }
    const active = document.activeElement;
    if (event.shiftKey && (active === first || active === dialog.current)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const spent = reading === null ? NO_AMOUNT : formatEur(reading.spent_micro_eur);
  const cap = reading === null ? NO_AMOUNT : formatEur(reading.cap_micro_eur);
  return (
    <div
      ref={dialog}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={bodyId}
      tabIndex={-1}
      onKeyDown={trap}
      className="fixed top-7 left-1/2 z-10 w-full max-w-[var(--spacing-modal)] -translate-x-1/2 border-2 border-accent-signal bg-surface-base p-6 font-serif text-body-prose text-text-primary"
    >
      <h2 id={titleId} className="font-serif text-card-title text-text-primary">
        {CAP_TITLE}
      </h2>
      <p id={bodyId} className="mt-3">
        {capBody(spent, cap)}
      </p>
      <div className="mt-5 flex justify-end">
        {/* "Raise cap in Settings" joins Dismiss with Epic 5, when the cap moves to Settings. */}
        <GhostButton label={DISMISS} onClick={onDismiss} />
      </div>
    </div>
  );
}
