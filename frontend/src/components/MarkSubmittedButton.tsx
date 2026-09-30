import { useCallback, useEffect, useRef, useState } from "react";

import type { ApplicationApi, BriefSubmitted } from "../api/application";
import { ApiRequestError, reasonOf } from "../api/http";
import { applicationNotMarked, CONFIRM_SUBMITTED, MARK_SUBMITTED } from "../copy/brief";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import { GHOST_BUTTON_CLASSES } from "./GhostButton";

/** The key that presses `Mark as submitted`, in either case and with no modifier; not a chord. */
const MARK_KEY = "m";
const CANCEL_KEY = "Escape";

/** The refusal that means the Application moved elsewhere (another tab, the CLI). */
export const ILLEGAL_TRANSITION = "illegal_transition";
/** The refusal that means the version sent is not the latest frozen one. */
export const PACKAGE_CHANGED = "package_changed";
/** The refusals after which the Brief is read again: the server knows something the footer does not. */
const RELOAD_ON: ReadonlySet<string> = new Set([ILLEGAL_TRANSITION, PACKAGE_CHANGED]);

/** How long a first press keeps the button armed as `Confirm submitted`, in milliseconds. */
export const CONFIRM_MS = 3000;

export interface MarkSubmitted {
  /** The first press arms the confirm; a press while armed sends the action; ignored in flight. */
  press: () => void;
  /** Disarm without sending anything (`Escape`). */
  cancel: () => void;
  /** A first press asked for confirmation less than `CONFIRM_MS` ago. */
  armed: boolean;
  /** The action is in flight. */
  busy: boolean;
  /** Why the last mark was refused, as the banner says it; `null` otherwise. */
  error: string | null;
  /** What this footer's own mark recorded; `null` before one succeeded. */
  submitted: BriefSubmitted | null;
}

/**
 * Mark as submitted's sequence (story 3.11): the first press (a click or `M`) only arms the
 * button as `Confirm submitted` for `CONFIRM_MS`; a second press inside that window sends the
 * named action (`api.markSubmitted`, a `POST` through `requestData`) for `version`, the one the
 * footer shows as last copied: the one Bruno pasted. After `CONFIRM_MS`, or on `cancel`, the
 * button reverts and nothing is sent. A refusal is the banner's `error`, and the button stays; a
 * success is the recorded version and time. There is no undo. An `illegal_transition` or
 * `package_changed` refusal also calls `onReload` (the Brief's reload), so a mark made elsewhere
 * replaces the button with the submitted line, and a newer frozen version shows in the footer.
 */
export function useMarkSubmitted(
  displayNo: number,
  api: ApplicationApi,
  version: number | null,
  onReload?: () => void,
): MarkSubmitted {
  const inFlight = useRef(false);
  const live = useRef(true);
  const [armedSerial, setArmedSerial] = useState<number | null>(null);
  const serial = useRef(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitted, setSubmitted] = useState<BriefSubmitted | null>(null);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    if (armedSerial === null) return undefined;
    const timer = window.setTimeout(() => setArmedSerial(null), CONFIRM_MS);
    return () => window.clearTimeout(timer);
  }, [armedSerial]);

  // A confirm names the version shown when it was armed: a new version (a copy) disarms it.
  useEffect(() => {
    setArmedSerial(null);
  }, [version]);

  const send = useCallback((): void => {
    if (version === null) return; // the footer offers no mark before a version is known
    inFlight.current = true;
    setBusy(true);
    setError(null);
    api
      .markSubmitted(displayNo, version)
      .then(
        (marked) => {
          if (live.current) setSubmitted({ package_version: marked.package_version, at: marked.at });
        },
        (err: unknown) => {
          if (!live.current) return;
          setError(applicationNotMarked(reasonOf(err)));
          if (err instanceof ApiRequestError && RELOAD_ON.has(err.code)) onReload?.();
        },
      )
      .finally(() => {
        inFlight.current = false;
        if (live.current) setBusy(false);
      });
  }, [api, displayNo, version, onReload]);

  const press = useCallback((): void => {
    if (inFlight.current) return;
    if (armedSerial === null) {
      serial.current += 1;
      setArmedSerial(serial.current);
      return;
    }
    setArmedSerial(null);
    send();
  }, [armedSerial, send]);

  const cancel = useCallback((): void => setArmedSerial(null), []);

  return { press, cancel, armed: armedSerial !== null, busy, error, submitted };
}

/**
 * `Mark as submitted`, a ghost button (DESIGN.md `ghost-button`). A first press turns it into
 * `Confirm submitted` for 3 s; a second press or `M` inside that window records the mark, and
 * `Escape` reverts it. `M` presses it from anywhere but a text entry, with no modifier held, not
 * on a key repeat and while no chord is pending. It is never `disabled`: while the action is in
 * flight it is `aria-busy` and a press does nothing.
 */
export function MarkSubmittedButton({ mark }: { mark: MarkSubmitted }) {
  const { press, cancel, armed, busy } = mark;
  useEffect(() => {
    // Capture phase, like Copy Package's `C`: runs before the chord listener settles a first key.
    const onKeyDown = (event: KeyboardEvent): void => {
      // An autofill keydown may carry no key; a held key repeats and must not confirm itself.
      if (typeof event.key !== "string" || event.repeat || event.isComposing) return;
      if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
      if (event.key === CANCEL_KEY) {
        if (armed) cancel();
        return;
      }
      if (event.key.toLowerCase() !== MARK_KEY) return;
      if (chordPending() || chordsHeld() || isEditable(event.target)) return;
      event.preventDefault();
      press();
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [press, cancel, armed]);

  return (
    <button
      type="button"
      data-part="mark-submitted"
      aria-busy={busy ? true : undefined}
      aria-keyshortcuts="M"
      onClick={press}
      className={GHOST_BUTTON_CLASSES}
    >
      {/* Polite: arming is announced without moving focus. */}
      <span aria-live="polite">{armed ? CONFIRM_SUBMITTED : MARK_SUBMITTED}</span>
    </button>
  );
}
