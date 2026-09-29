/**
 * The global chord registry (EXPERIENCE.md, Global keyboard map): two-key sequences such as
 * `g d`, typed anywhere in the app.
 *
 * - `registerChord("g d", handler)` returns the function that unregisters it. Only registered
 *   chords act: a sequence nothing registered (`g h` before History exists) does nothing.
 * - The second key must follow the first within `CHORD_TIMEOUT_MS`.
 * - Keys are ignored while focus is in an input, a textarea, a select or an editable element;
 *   while Ctrl, Alt or Meta is held; when a component already handled the key; and while a
 *   hold is taken (`holdChords`, by the cost cap modal).
 * - One document listener serves every chord; it is attached with the first registration and
 *   removed with the last.
 */

/** How long the second key of a chord may wait for, in milliseconds. */
export const CHORD_TIMEOUT_MS = 1000;

type Handler = () => void;

interface Pending {
  key: string;
  at: number;
}

let chords: ReadonlyMap<string, Handler> = new Map();
let holds = 0;
let pending: Pending | null = null;
let listening = false;

/** Keys that only modify another key: they neither start nor break a chord. */
const MODIFIER_KEYS: ReadonlySet<string> = new Set(["Shift", "Control", "Alt", "Meta", "CapsLock"]);

const EDITABLE = "input, textarea, select, [contenteditable]:not([contenteditable='false'])";

/**
 * Whether `target` takes typed text, where a letter is text and never a chord, nor a
 * single-letter shortcut (the field panel's `F`).
 */
export function isEditable(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  return target.closest(EDITABLE) !== null;
}

function ignored(event: KeyboardEvent): boolean {
  return (
    event.defaultPrevented ||
    event.ctrlKey ||
    event.altKey ||
    event.metaKey ||
    holds > 0 ||
    isEditable(event.target)
  );
}

function startsAChord(key: string): boolean {
  return [...chords.keys()].some((sequence) => sequence.startsWith(`${key} `));
}

function onKeyDown(event: KeyboardEvent): void {
  if (MODIFIER_KEYS.has(event.key)) return;
  if (ignored(event) || event.key.length !== 1) {
    pending = null;
    return;
  }
  const key = event.key.toLowerCase();
  const now = Date.now();
  const first = pending !== null && now - pending.at <= CHORD_TIMEOUT_MS ? pending.key : null;
  pending = null;
  if (first !== null) {
    const handler = chords.get(`${first} ${key}`);
    if (handler !== undefined) {
      event.preventDefault();
      handler();
      return;
    }
  }
  if (startsAChord(key)) pending = { key, at: now };
}

function listen(): void {
  if (listening) return;
  document.addEventListener("keydown", onKeyDown);
  listening = true;
}

function stopListening(): void {
  if (!listening) return;
  document.removeEventListener("keydown", onKeyDown);
  listening = false;
  pending = null;
}

/** A chord is two single keys separated by one space, such as `g d`. */
function checked(sequence: string): string {
  const keys = sequence.toLowerCase().split(" ");
  if (keys.length !== 2 || keys.some((key) => key.length !== 1)) {
    throw new Error(`A chord is two single keys separated by a space, not "${sequence}"`);
  }
  return keys.join(" ");
}

/**
 * Whether the first key of a chord was typed and still waits for its second: a component that
 * binds a single letter (the rail's `s`) leaves the key to the chord meanwhile.
 */
export function chordPending(): boolean {
  return pending !== null && Date.now() - pending.at <= CHORD_TIMEOUT_MS;
}

/** Whether a hold is taken (the cost cap modal): single-letter shortcuts wait too. */
export function chordsHeld(): boolean {
  return holds > 0;
}

/** Register `handler` for `sequence`; the returned function unregisters it. */
export function registerChord(sequence: string, handler: Handler): () => void {
  const key = checked(sequence);
  if (chords.has(key)) throw new Error(`The chord "${key}" is already registered`);
  chords = new Map([...chords, [key, handler]]);
  listen();
  return () => {
    if (chords.get(key) !== handler) return;
    chords = new Map([...chords].filter(([registered]) => registered !== key));
    if (chords.size === 0) stopListening();
  };
}

/** Suspend every chord until the returned function is called (the cost cap modal). */
export function holdChords(): () => void {
  holds += 1;
  pending = null;
  let released = false;
  return () => {
    if (released) return;
    released = true;
    holds -= 1;
  };
}
