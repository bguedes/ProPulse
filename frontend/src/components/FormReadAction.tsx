import { useId, useState } from "react";

import { type FormRead, readForm } from "../api/formRead";
import { reasonOf } from "../api/http";
import type { AtsTarget, FormReadability } from "../api/offers";
import {
  formReadFailed,
  formReadLine,
  keptList,
  NOT_STORED,
  NOT_STORED_PLAIN,
  QUESTIONS_CHANGED,
  READ_FORM,
  READ_FORM_AGAIN,
  READ_OUTCOMES,
  READING_FORM,
  readFormName,
  unreadableReason,
} from "../copy/formRead";
import { GHOST_BUTTON_CLASSES } from "./GhostButton";

/** Reads an Offer's form; the default sends `POST /api/offers/{ref}/form/read`. */
export type ReadFormApi = (ref: number) => Promise<FormRead>;

/**
 * The one line after a read: the counts of a stored list (and whether its questions changed);
 * else what stopped it or why nothing was stored, then which list stays, by its source.
 */
export function outcomeLine(read: FormRead): string {
  const kept = keptList(read.field_list.source ?? "anticipated");
  if (read.status !== "ok") return `${READ_OUTCOMES[read.status]} : ${kept}`;
  if (!read.stored) {
    const note = read.note;
    const why = note === null || note === undefined || note === "questions_changed"
      ? NOT_STORED_PLAIN
      : NOT_STORED[note];
    return `${why} : ${kept}`;
  }
  const questions = read.field_list.fields.filter((field) => field.kind === "open_question");
  const line = formReadLine(read.field_list.fields.length, questions.length);
  return read.note === "questions_changed" ? `${line} · ${QUESTIONS_CHANGED}` : line;
}

/**
 * The field panel's `Lire le formulaire` action (story 6.4), or `Relire le formulaire` once the
 * list was read. Disabled, with its reason inline, when the server says the form cannot be read;
 * it stays focusable (`aria-disabled`), so the reason is heard on keyboard focus. Pressing it
 * opens a visible browser window on the apply URL: its accessible name says so. While the read
 * runs it is busy; then one plain line names the outcome, and a stored list replaces the shown
 * one through `onRead`. Nothing here decides whether a form may be read: the server does.
 */
export function FormReadAction({
  displayNo,
  readability,
  observed,
  onRead,
  api = readForm,
}: {
  displayNo: number;
  readability: FormReadability;
  /** Whether the list shown was read from the form. */
  observed: boolean;
  /** Receives the field list after a read. */
  onRead: (list: AtsTarget) => void;
  api?: ReadFormApi;
}) {
  const [busy, setBusy] = useState(false);
  const [line, setLine] = useState<string | null>(null);
  const reasonId = useId();
  const blocked = !readability.readable;

  const read = (): void => {
    if (blocked || busy) return;
    setBusy(true);
    setLine(null);
    api(displayNo).then(
      (result) => {
        setBusy(false);
        setLine(outcomeLine(result));
        onRead(result.field_list);
      },
      (err: unknown) => {
        setBusy(false);
        setLine(formReadFailed(reasonOf(err)));
      },
    );
  };

  const reason =
    blocked && readability.reason !== null && readability.reason !== undefined
      ? unreadableReason(readability.reason, readability.board ?? null)
      : null;
  return (
    <div data-part="form-read" className="mt-2">
      <button
        type="button"
        data-part="form-read-action"
        aria-disabled={blocked || busy}
        aria-busy={busy}
        aria-label={busy ? READING_FORM : readFormName(observed)}
        aria-describedby={reason === null ? undefined : reasonId}
        onClick={read}
        className={`${GHOST_BUTTON_CLASSES} aria-disabled:cursor-default aria-disabled:text-text-annotation`}
      >
        {busy ? READING_FORM : observed ? READ_FORM_AGAIN : READ_FORM}
      </button>
      {reason === null ? null : (
        <p id={reasonId} data-part="form-read-reason" className="mt-1 font-mono text-row-meta text-text-annotation">
          {reason}
        </p>
      )}
      {line === null ? null : (
        <p role="status" data-part="form-read-outcome" className="mt-1 font-mono text-row-meta text-text-primary">
          {line}
        </p>
      )}
    </div>
  );
}
