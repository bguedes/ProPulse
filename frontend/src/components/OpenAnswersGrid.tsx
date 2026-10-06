import { type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";

import { type AnswerLanguage, type AnswersApi, type AnswerView, SERVER_ANSWERS } from "../api/answers";
import { reasonOf } from "../api/http";
import { registerFlush } from "../answers/flush";
import type { CellFlush } from "../answers/useAnswerCell";
import {
  answerNotCleared,
  DELETE_MY_TEXT,
  deleteAnswerName,
  NO_LONGER_ASKED,
  NO_OPEN_QUESTION,
  SECTION_ANSWERS,
} from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { OpenAnswerCell } from "./OpenAnswerCell";

/** An edit kept for a field the form no longer asks: shown, never edited, and deletable. */
function RetiredAnswer({
  displayNo,
  answer,
  api,
  onCleared,
}: {
  displayNo: number;
  answer: AnswerView;
  api: AnswersApi;
  onCleared: (field: string) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const clear = (): void => {
    if (busy) return;
    setBusy(true);
    api.clear(displayNo, answer.field).then(
      () => {
        setBusy(false);
        onCleared(answer.field);
      },
      (err: unknown) => {
        setBusy(false);
        setError(answerNotCleared(reasonOf(err)));
      },
    );
  };
  return (
    <li data-part="retired-answer" className="border border-rule-faint bg-surface-card px-4 py-3">
      <p className="font-mono text-data-tag text-text-annotation [font-variant-caps:all-small-caps]">
        {answer.field}
      </p>
      <p className="mt-2 font-serif text-body-prose break-words whitespace-pre-wrap text-text-primary">
        {answer.text}
      </p>
      {error === null ? null : (
        <div className="mt-2">
          <InlineErrorBanner message={error} onRetry={clear} />
        </div>
      )}
      <div className="mt-2">
        <GhostButton
          label={DELETE_MY_TEXT}
          name={deleteAnswerName(answer.field)}
          onClick={clear}
          disabled={busy}
        />
      </div>
    </li>
  );
}

interface OpenAnswersGridProps {
  /** The Offer's number. */
  displayNo: number;
  /** The Offer detail's `answers`: `null` renders nothing. */
  answers: readonly AnswerView[] | null | undefined;
  /** The Offer's target language, named by a language mismatch. */
  targetLanguage?: AnswerLanguage | null | undefined;
  api?: AnswersApi;
  /** An action beside the header (the Brief's `Copy section`). */
  action?: ReactNode;
  /** A banner under the header, inside the region (the Brief's copy failure). */
  banner?: ReactNode;
  /**
   * Set to a reader of the asked questions' current texts, typed or loaded, in order (the
   * Brief's `Copy section` copies what is on screen, not what was last read).
   */
  currentTexts?: { current: (() => { field: string; text: string }[]) | null };
  /** The questions drafted after the latest read, marked until the fill (story 9.5). */
  newLabels?: readonly string[];
}

/**
 * The drafted answers to an Offer's open questions (story 3.8B), in its detail pane after the
 * generation panel; the Brief of story 3.9 reuses it. The asked questions come first, one
 * `OpenAnswerCell` each in a two-column grid; the edits of questions the form no longer asks
 * follow under their own heading, each with `Delete my text` and no editing (a deleted one
 * leaves the grid, focus moving to its heading, until the next list from the server). Without an open
 * question, one line says so; without any draft or edit (`null`), nothing renders.
 *
 * While mounted, the grid registers its flush (`answers/flush.ts`), which sends every pending
 * edit at once; it also runs when a text loses focus and on `pagehide` (with `keepalive`), and
 * each cell sends its own pending edit, with `keepalive`, as it unmounts.
 */
export function OpenAnswersGrid({
  displayNo,
  answers,
  targetLanguage,
  api = SERVER_ANSWERS,
  action = null,
  banner = null,
  currentTexts,
  newLabels = [],
}: OpenAnswersGridProps) {
  const titleId = useId();
  const retiredId = useId();
  const cells = useRef(new Set<CellFlush>());
  const heading = useRef<HTMLHeadingElement>(null);
  const [cleared, setCleared] = useState<ReadonlySet<string>>(new Set());
  const texts = useRef(new Map<string, string>());
  const onText = useCallback((field: string, text: string): void => {
    texts.current.set(field, text);
  }, []);

  useEffect(() => {
    if (currentTexts === undefined) return undefined;
    currentTexts.current = () =>
      (answers ?? [])
        .filter((answer) => answer.asked)
        .map((answer) => ({ field: answer.field, text: texts.current.get(answer.field) ?? answer.text }));
    return () => {
      currentTexts.current = null;
    };
  }, [answers, currentTexts]);

  // A new list from the server is the truth again: nothing stays hidden locally.
  useEffect(() => {
    setCleared(new Set());
  }, [answers]);

  const register = useCallback((flush: CellFlush): (() => void) => {
    cells.current.add(flush);
    return () => {
      cells.current.delete(flush);
    };
  }, []);

  const flushCells = useCallback(async (keepalive: boolean): Promise<void> => {
    await Promise.allSettled([...cells.current].map((flush) => flush(keepalive)));
  }, []);

  useEffect(() => registerFlush(() => flushCells(false)), [flushCells]);

  useEffect(() => {
    const onHide = (): void => void flushCells(true);
    window.addEventListener("pagehide", onHide);
    return () => window.removeEventListener("pagehide", onHide);
  }, [flushCells]);

  const onCleared = useCallback((field: string): void => {
    setCleared((current) => new Set([...current, field]));
    heading.current?.focus();
  }, []);

  if (answers === null || answers === undefined) return null;
  const asked = answers.filter((answer) => answer.asked);
  const retired = answers.filter((answer) => !answer.asked && !cleared.has(answer.field));
  return (
    <section
      aria-labelledby={titleId}
      data-part="answers-grid"
      className="mt-5 max-w-[var(--spacing-measure)]"
    >
      <div className="flex items-baseline justify-between gap-4">
        <h3
          id={titleId}
          ref={heading}
          tabIndex={-1}
          className="font-mono text-section-label text-text-annotation uppercase"
        >
          {SECTION_ANSWERS}
        </h3>
        {action}
      </div>
      {banner}
      {asked.length === 0 && retired.length === 0 ? (
        <p className="mt-2 font-serif text-body-prose text-text-secondary">{NO_OPEN_QUESTION}</p>
      ) : null}
      {asked.length === 0 ? null : (
        <div data-part="answer-cells" className="answers-grid mt-2">
          {asked.map((answer) => (
            <OpenAnswerCell
              key={answer.field}
              displayNo={displayNo}
              answer={answer}
              api={api}
              targetLanguage={targetLanguage}
              register={register}
              onBlur={() => void flushCells(false)}
              onText={onText}
              isNew={newLabels.includes(answer.field)}
            />
          ))}
        </div>
      )}
      {retired.length === 0 ? null : (
        <>
          <h4 id={retiredId} className="mt-4 font-mono text-section-label text-text-annotation uppercase">
            {NO_LONGER_ASKED}
          </h4>
          <ul aria-labelledby={retiredId} className="mt-2 flex flex-col gap-3">
            {retired.map((answer) => (
              <RetiredAnswer
                key={answer.field}
                displayNo={displayNo}
                answer={answer}
                api={api}
                onCleared={onCleared}
              />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
