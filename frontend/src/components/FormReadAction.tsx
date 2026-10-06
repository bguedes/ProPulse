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
  READING_FORM,
  readFormName,
  unreadableReason,
} from "../copy/formRead";
import { type CopyRoute, RETRY_ACTION } from "../copy/fallback";
import { PRESS_RUNNING } from "../copy/prefill";
import type { CopyPackage } from "./CopyPackageButton";
import { DriverOutcomeBanner } from "./DriverOutcomeBanner";
import { GHOST_BUTTON_CLASSES } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { type RegenerateAnswers, RegenerateAction } from "./RegenerateAnswers";

/** Reads an Offer's form; the default sends `POST /api/offers/{ref}/form/read`. */
export type ReadFormApi = (ref: number) => Promise<FormRead>;

/** Which list stays after a read that stored nothing, as a sentence. */
export function keptSentence(read: FormRead): string {
  const kept = keptList(read.field_list.source ?? "anticipated");
  return `${kept.charAt(0).toUpperCase()}${kept.slice(1)}.`;
}

/**
 * The one line after an `ok` read: the counts of a stored list (and whether its questions
 * changed), else why nothing was stored, then which list stays, by its source. A read that did
 * not end `ok` is a banner, never a line.
 */
export function outcomeLine(read: FormRead): string {
  const kept = keptList(read.field_list.source ?? "anticipated");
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
 * The field panel's secondary read (stories 6.4, 9.5): `Lire le formulaire` before the first read,
 * `Relire le formulaire` after. `Pré-remplir` reads the form itself, so this read is never
 * required before a pre-fill; it stays to refresh the list on demand. While a press runs
 * (`pressing`), it waits, saying `Pré-remplissage en cours`: the server refuses it then too.
 * Disabled, with its reason inline, when the server says the form cannot be read;
 * it stays focusable (`aria-disabled`), so the reason is heard on keyboard focus. Pressing it
 * opens a visible browser window on the apply URL: its accessible name says so. While the read
 * runs it is busy; then an `ok` read is one plain line, and a stored list replaces the shown one
 * through `onRead`. Any other status is story 6.6's banner, inside this block under the button:
 * its sentence, remedy and wall, `Réessayer` where the server allows it, the page as a plain
 * link, and the Brief's Copy Package (`copy`). A request that failed is the inline error banner,
 * with a retry while the form may be read. Nothing here decides whether a form may be read: the
 * server does.
 */
export function FormReadAction({
  displayNo,
  readability,
  observed,
  onRead,
  api = readForm,
  applyUrl = "",
  copy = null,
  copyRoute = "none",
  onRegenerateAnswers,
  pressing = false,
}: {
  displayNo: number;
  readability: FormReadability;
  /** Whether the list shown was read from the form: `Relire`, else `Lire`. */
  observed: boolean;
  /** A press of this Offer is reading or filling its form (story 9.5): the read waits. */
  pressing?: boolean;
  /** Receives the field list after a read. */
  onRead: (list: AtsTarget) => void;
  api?: ReadFormApi;
  /** The employer page, offered as a plain link by a banner that allows it. */
  applyUrl?: string;
  /** The Brief's Copy Package, pressed by a banner's `Copier le paquet`; none elsewhere. */
  copy?: CopyPackage | null;
  /** Where the package comes from without `copy`: the Brief (outside it), or not yet. */
  copyRoute?: Exclude<CopyRoute, "here">;
  /** Starts the answers-only job: offered under a read that changed the questions (9.2). */
  onRegenerateAnswers?: RegenerateAnswers | undefined;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<FormRead | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const reasonId = useId();
  const blocked = !readability.readable || pressing;

  const read = (): void => {
    if (blocked || busy) return;
    setBusy(true);
    setResult(null);
    setFailure(null);
    api(displayNo).then(
      (answered) => {
        setBusy(false);
        setResult(answered);
        onRead(answered.field_list);
      },
      (err: unknown) => {
        setBusy(false);
        setFailure(formReadFailed(reasonOf(err)));
      },
    );
  };

  const reason = pressing
    ? PRESS_RUNNING
    : !readability.readable && readability.reason !== null && readability.reason !== undefined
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
      {result === null ? null : result.status === "ok" || result.banner === null || result.banner === undefined ? (
        <>
          <p role="status" data-part="form-read-outcome" className="mt-1 font-mono text-row-meta text-text-primary">
            {outcomeLine(result)}
          </p>
          {result.note === "questions_changed" && onRegenerateAnswers !== undefined ? (
            <RegenerateAction regenerate={onRegenerateAnswers} />
          ) : null}
        </>
      ) : (
        <div data-part="form-read-outcome" className="mt-2 max-w-[var(--spacing-measure)]">
          <DriverOutcomeBanner
            action="read"
            status={result.status}
            banner={result.banner}
            fresh
            remedyCode={result.remedy_code}
            wallMarkers={result.wall_markers}
            refusedAs={result.refused_as}
            note={keptSentence(result)}
            applyUrl={applyUrl}
            onRetry={blocked ? undefined : read}
            copy={copy}
            copyRoute={copyRoute}
          />
        </div>
      )}
      {failure === null ? null : (
        <div data-part="form-read-failure" className="mt-2 max-w-[var(--spacing-measure)]">
          {blocked ? (
            <InlineErrorBanner message={failure} />
          ) : (
            <InlineErrorBanner message={failure} onRetry={read} retryLabel={RETRY_ACTION} />
          )}
        </div>
      )}
    </div>
  );
}
