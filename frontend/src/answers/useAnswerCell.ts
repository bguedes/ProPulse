/**
 * One answer cell's editing and saving (story 3.8B).
 *
 * - The local text follows every keystroke; it is `edited` as soon as it differs from the text
 *   last loaded (or when the server says so).
 * - Every change restarts a `SAVE_DEBOUNCE_MS` timer; at its end the text is sent. A text blank
 *   after trimming is never sent: it leaves nothing pending and clears a save error (`blank`
 *   then holds, and the stored edit or the draft stands). A text equal to the one loaded is not
 *   sent either.
 * - Requests run one at a time, in order: a newer text waits for the one in flight and is sent
 *   next. A saved answer replaces the cell's view, so the flags follow the saved text, and its
 *   text replaces the local one when that has not changed since it was sent (the server may
 *   normalise it). A failure keeps the local text, sets `saveError`, and the next flush or
 *   `retry` resends it. `status` says whether a save is running or done.
 * - `flush(keepalive)` sends the pending edit at once and resolves when it is saved or failed;
 *   it never rejects. The cell flushes itself with `keepalive` when it unmounts.
 * - A new view from the Offer detail (a re-read after a generation) is taken at once when the
 *   cell holds nothing pending; otherwise it is kept aside and taken once the cell settles with
 *   nothing pending, unless a save or clear answered a newer view meanwhile.
 * - `takeDraft()` clears the edit (`DELETE`) so the draft stands again; its answer replaces both
 *   the view and the text. A failed clear restores the pending edit, which is saved as usual.
 *   A clear already running is not sent twice.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import type { AnswersApi, AnswerView } from "../api/answers";
import { reasonOf } from "../api/http";
import { answerNotCleared, answerNotSaved } from "../copy/offers";

/** How long the text must rest before it is saved, in milliseconds. */
export const SAVE_DEBOUNCE_MS = 600;

/** Sends a cell's pending edit; `keepalive` lets the request outlive the page. */
export type CellFlush = (keepalive: boolean) => Promise<void>;

/** Where the cell's saving stands, announced politely. */
export type SaveStatus = "idle" | "saving" | "saved";

export interface AnswerCellState {
  view: AnswerView;
  text: string;
  /** Bruno's text stands in for the draft, stored or not yet. */
  edited: boolean;
  /** The local text is blank after trimming, and differs from the one loaded: not sent. */
  blank: boolean;
  status: SaveStatus;
  saveError: string | null;
  clearError: string | null;
  change: (text: string) => void;
  flush: CellFlush;
  /** Send the text again after a failed save. */
  retry: () => void;
  /** Clear Bruno's edit so the new draft stands. */
  takeDraft: () => Promise<void>;
}

export function useAnswerCell(ref: number, answer: AnswerView, api: AnswersApi): AnswerCellState {
  const field = answer.field;
  const [view, setView] = useState(answer);
  const [text, setText] = useState(answer.text);
  const [loaded, setLoaded] = useState(answer.text);
  const [status, setStatus] = useState<SaveStatus>("idle");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [clearError, setClearError] = useState<string | null>(null);
  const textRef = useRef(answer.text);
  const loadedRef = useRef(answer.text);
  /** The local text holds a change not yet sent. */
  const dirty = useRef(false);
  /** Requests queued or in flight. */
  const busy = useRef(0);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const seen = useRef(JSON.stringify(answer));
  /** A view from the detail that arrived while something was pending. */
  const aside = useRef<AnswerView | null>(null);
  const clearing = useRef<Promise<void> | null>(null);

  const takeLoaded = useCallback((next: AnswerView, withText: boolean): void => {
    setView(next);
    loadedRef.current = next.text;
    setLoaded(next.text);
    if (withText) {
      textRef.current = next.text;
      setText(next.text);
    }
  }, []);

  const pending = (): boolean => dirty.current || busy.current > 0;

  const takeAside = useCallback((): void => {
    const next = aside.current;
    if (next === null || dirty.current || busy.current > 0) return;
    aside.current = null;
    takeLoaded(next, true);
  }, [takeLoaded]);

  const enqueue = useCallback(
    (task: () => Promise<void>): Promise<void> => {
      busy.current += 1;
      const next = queue.current.then(task).finally(() => {
        busy.current -= 1;
        takeAside();
      });
      queue.current = next;
      return next;
    },
    [takeAside],
  );

  const send = useCallback(
    async (keepalive: boolean): Promise<void> => {
      if (!dirty.current) return;
      const sending = textRef.current;
      if (sending.trim() === "" || sending === loadedRef.current) {
        // Nothing to store: the stored edit or the draft stands.
        dirty.current = false;
        setSaveError(null);
        return;
      }
      dirty.current = false;
      setStatus("saving");
      try {
        const saved = await api.save(ref, field, sending, keepalive);
        aside.current = null;
        takeLoaded(saved, textRef.current === sending);
        setSaveError(null);
        setStatus("saved");
      } catch (err: unknown) {
        dirty.current = true;
        setStatus("idle");
        setSaveError(answerNotSaved(reasonOf(err)));
      }
    },
    [api, field, ref, takeLoaded],
  );

  const stopTimer = (): void => {
    if (timer.current !== undefined) clearTimeout(timer.current);
    timer.current = undefined;
  };

  const flush = useCallback<CellFlush>(
    (keepalive) => {
      stopTimer();
      return enqueue(() => send(keepalive));
    },
    [enqueue, send],
  );

  const flushRef = useRef(flush);
  useEffect(() => {
    flushRef.current = flush;
  }, [flush]);

  const schedule = useCallback((): void => {
    stopTimer();
    timer.current = setTimeout(() => {
      timer.current = undefined;
      void flushRef.current(false);
    }, SAVE_DEBOUNCE_MS);
  }, []);

  const change = useCallback(
    (next: string): void => {
      textRef.current = next;
      dirty.current = true;
      setText(next);
      schedule();
    },
    [schedule],
  );

  const takeDraft = useCallback((): Promise<void> => {
    if (clearing.current !== null) return clearing.current;
    const wasDirty = dirty.current;
    stopTimer();
    dirty.current = false;
    const running = enqueue(async () => {
      try {
        const cleared = await api.clear(ref, field);
        aside.current = null;
        takeLoaded(cleared, !dirty.current);
        setClearError(null);
        setSaveError(null);
      } catch (err: unknown) {
        setClearError(answerNotCleared(reasonOf(err)));
        if (wasDirty && !dirty.current) {
          dirty.current = true;
          schedule();
        }
      }
    }).finally(() => {
      clearing.current = null;
    });
    clearing.current = running;
    return running;
  }, [api, enqueue, field, ref, schedule, takeLoaded]);

  useEffect(() => {
    const key = JSON.stringify(answer);
    if (key === seen.current) return;
    seen.current = key;
    if (pending()) aside.current = answer;
    else takeLoaded(answer, true);
  }, [answer, takeLoaded]);

  useEffect(
    () => () => {
      // The cell goes (the pane closes, another Offer is picked): its pending edit leaves now.
      if (dirty.current) void flushRef.current(true);
      else stopTimer();
    },
    [],
  );

  return {
    view,
    text,
    edited: view.edited || text !== loaded,
    blank: text !== loaded && text.trim() === "",
    status,
    saveError,
    clearError,
    change,
    flush,
    retry: () => void flush(false),
    takeDraft,
  };
}
