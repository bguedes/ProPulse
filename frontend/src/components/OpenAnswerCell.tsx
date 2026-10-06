import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { type AnswerLanguage, type AnswersApi, type AnswerView, MAX_ANSWER_LENGTH } from "../api/answers";
import { reasonOf } from "../api/http";
import { type CellFlush, type SaveStatus, useAnswerCell } from "../answers/useAnswerCell";
import { copyText } from "../clipboard/copyText";
import {
  ANSWER_SAVED,
  ANSWER_SAVING,
  ANSWER_STALE,
  QUESTION_CHANGED,
  answerCut,
  answerLength,
  answerNotCopied,
  BLANK_NOT_SAVED,
  BLANK_NOT_SAVED_EDIT,
  CLAIM_NOT_CHECKED,
  CLAIM_REASON_LEADS,
  COPY_FIELD,
  copyFieldName,
  DRAFT_CHANGED,
  EDITED_BY_HAND,
  KEEP_MINE,
  languageMismatch,
  overBudget,
  quotedClaim,
  REPLACE,
  REPLACE_CONFIRM,
  toneViolation,
  USE_NEW_DRAFT,
} from "../copy/offers";
import { useToast } from "../toast/ToastProvider";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { NEW_DRAFT } from "../copy/prefill";

/** The cell's classes: a paper-ruled border, vermillion once edited (tokens only). */
export const CELL_CLASSES = "min-w-0 border bg-surface-card px-4 py-3";
export const CELL_BORDER = "border-rule-faint";
export const CELL_BORDER_EDITED = "border-accent-signal";

const STATUS_LINES = {
  idle: "",
  saving: ANSWER_SAVING,
  saved: ANSWER_SAVED,
} as const satisfies Record<SaveStatus, string>;

/** What a cell's copy action writes: `label: text`. */
export function answerClipboardText(field: string, text: string): string {
  return `${field}: ${text}`;
}

/** `text` cut to `MAX_ANSWER_LENGTH` code points (the server's count), and whether it was. */
export function withinLimit(text: string): { text: string; cut: boolean } {
  const points = [...text];
  if (points.length <= MAX_ANSWER_LENGTH) return { text, cut: false };
  return { text: points.slice(0, MAX_ANSWER_LENGTH).join(""), cut: true };
}

/** The language an answer should be in: the Offer's, else the other of the two. */
function targetOf(written: AnswerLanguage, target: AnswerLanguage | null | undefined): AnswerLanguage {
  if (target !== null && target !== undefined && target !== written) return target;
  return written === "en" ? "fr" : "en";
}

/** Code points, as the server counts them against the budget. */
function lengthOf(text: string): number {
  return [...text].length;
}

/** One flag line: its words, then a quoted sentence in mono when it names one. */
export interface FlagLine {
  text: string;
  quote: string | null;
}

function plain(text: string): FlagLine {
  return { text, quote: null };
}

/**
 * The claim lines of a view: one per invented claim, or `Not checked` for a draft the check
 * did not read. Only while the shown text is the draft: an edit is Bruno's own words.
 */
export function claimLines(view: AnswerView, edited: boolean): FlagLine[] {
  if (edited || view.edited || view.draft === null || view.draft === undefined) return [];
  if (view.claim_check === null || view.claim_check === undefined) return [plain(CLAIM_NOT_CHECKED)];
  return view.invented_claims.map((claim) => ({
    text: CLAIM_REASON_LEADS[claim.reason],
    quote: quotedClaim(claim.text),
  }));
}

/** The flag lines of a view: tone, language, invented claims, staleness, a changed question. */
function flagLines(view: AnswerView, target: AnswerLanguage | null | undefined, edited: boolean): FlagLine[] {
  const mismatch = view.language_mismatch;
  return [
    ...view.tone_violations.map((violation) => plain(toneViolation(violation))),
    ...(mismatch === null || mismatch === undefined
      ? []
      : [plain(languageMismatch(mismatch, targetOf(mismatch, target)))]),
    ...claimLines(view, edited),
    ...(view.stale && !view.edited && !edited ? [plain(ANSWER_STALE)] : []),
    ...(view.question_changed === true ? [plain(QUESTION_CHANGED)] : []),
  ];
}

function DraftChanged({ onReplace, onDone }: { onReplace: () => void; onDone: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const question = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (confirming) question.current?.focus();
  }, [confirming]);
  return (
    <div data-part="draft-changed" className="mt-2 flex flex-col items-start gap-2">
      <p className="font-serif text-body-prose text-text-secondary">{DRAFT_CHANGED}</p>
      {confirming ? (
        <div className="flex flex-wrap items-baseline gap-3">
          <p ref={question} tabIndex={-1} className="font-serif text-body-prose text-text-primary">
            {REPLACE_CONFIRM}
          </p>
          <GhostButton
            label={REPLACE}
            onClick={() => {
              setConfirming(false);
              onReplace();
              onDone();
            }}
          />
          <GhostButton
            label={KEEP_MINE}
            onClick={() => {
              setConfirming(false);
              onDone();
            }}
          />
        </div>
      ) : (
        <GhostButton label={USE_NEW_DRAFT} onClick={() => setConfirming(true)} />
      )}
    </div>
  );
}

interface OpenAnswerCellProps {
  /** The Offer's number. */
  displayNo: number;
  answer: AnswerView;
  api: AnswersApi;
  /** The Offer's target language, named by a language mismatch. */
  targetLanguage?: AnswerLanguage | null | undefined;
  /** Add the cell's flush to the grid's; returns the removal. */
  register: (flush: CellFlush) => () => void;
  /** The grid's flush, run when the text loses focus. */
  onBlur: () => void;
  /** Told the cell's current text, typed or loaded, as it changes. */
  onText?: (field: string, text: string) => void;
  /** Drafted after the latest read of the form, and to be read before the fill (story 9.5). */
  isNew?: boolean;
}

/**
 * One open question of an Offer (story 3.8B): its label in mono small caps, its text in a
 * serif field that grows with its content, its length against the budget (and by how much it
 * is over), its tone, language, invented-claim and staleness flags (all describing the field;
 * an invented claim quotes its sentence in mono, and only while the draft is shown), a polite save
 * status, and a `Copy` action writing `label: text`. The text is held to `MAX_ANSWER_LENGTH`
 * code points; a longer paste is cut, and a line says so. Once Bruno's text stands in for the
 * draft, the border turns vermillion and the label gains ` · edited by hand`. When the draft
 * was generated again after the edit, `Use the new draft` asks before it clears the edit; the
 * edit is never replaced on its own, and either answer returns focus to the text. Every failure
 * is a banner in the cell with its retry, the local text kept.
 */
export function OpenAnswerCell({
  displayNo,
  answer,
  api,
  targetLanguage,
  register,
  onBlur,
  onText,
  isNew = false,
}: OpenAnswerCellProps) {
  const cell = useAnswerCell(displayNo, answer, api);
  const [copyError, setCopyError] = useState<string | null>(null);
  const [cut, setCut] = useState(false);
  const toast = useToast();
  const inputId = useId();
  const baseId = useId();
  const area = useRef<HTMLTextAreaElement>(null);
  const { flush } = cell;

  useEffect(() => register(flush), [register, flush]);
  useEffect(() => onText?.(answer.field, cell.text), [onText, answer.field, cell.text]);

  useLayoutEffect(() => {
    const element = area.current;
    if (element === null) return;
    element.style.height = "auto";
    element.style.height = `${element.scrollHeight}px`;
  }, [cell.text]);

  const copy = (): void => {
    copyText(answerClipboardText(answer.field, cell.text)).then(
      () => {
        setCopyError(null);
        toast.show("Copied to clipboard");
      },
      (err: unknown) => setCopyError(answerNotCopied(reasonOf(err))),
    );
  };

  const onChange = (value: string): void => {
    const held = withinLimit(value);
    setCut(held.cut);
    cell.change(held.text);
  };

  const budget = cell.view.char_budget;
  const length = lengthOf(cell.text);
  const over = length > budget;
  const flags = flagLines(cell.view, targetLanguage, cell.edited);
  const lengthId = `${baseId}-length`;
  const overId = `${baseId}-over`;
  const flagId = (index: number): string => `${baseId}-flag-${index}`;
  const describedBy = [lengthId, ...(over ? [overId] : []), ...flags.map((_, index) => flagId(index))];
  return (
    <div
      data-part="answer-cell"
      data-edited={cell.edited ? "" : undefined}
      className={`${CELL_CLASSES} ${cell.edited ? CELL_BORDER_EDITED : CELL_BORDER}`}
    >
      <label
        htmlFor={inputId}
        data-part="answer-label"
        className="block font-mono text-data-tag text-text-annotation [font-variant-caps:all-small-caps]"
      >
        {answer.field}
        {isNew ? (
          <span data-part="new-draft-mark" className="font-serif text-accent-signal [font-variant-caps:normal]">
            {` · ${NEW_DRAFT}`}
          </span>
        ) : null}
        {cell.edited ? (
          <span
            data-part="edited-mark"
            className="font-serif text-accent-signal italic [font-variant-caps:normal]"
          >
            {EDITED_BY_HAND}
          </span>
        ) : null}
      </label>
      <textarea
        ref={area}
        id={inputId}
        rows={3}
        value={cell.text}
        aria-describedby={describedBy.join(" ")}
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
        className="mt-2 block w-full resize-none overflow-hidden rounded-none border border-rule-faint bg-surface-base px-3 py-2 font-serif text-body-prose text-text-primary"
      />
      <p id={lengthId} data-part="answer-length" className="mt-1 font-mono text-row-meta text-text-annotation">
        {answerLength(length, budget)}
      </p>
      <p aria-live="polite" data-part="save-status" className="font-mono text-row-meta text-text-annotation">
        {STATUS_LINES[cell.status]}
      </p>
      {over ? (
        <p id={overId} data-part="over-budget" className="font-mono text-row-meta text-text-primary">
          {overBudget(length - budget, budget)}
        </p>
      ) : null}
      {cut ? (
        <p data-part="cut-note" className="font-serif text-body-prose text-text-secondary">
          {answerCut(MAX_ANSWER_LENGTH)}
        </p>
      ) : null}
      {cell.blank ? (
        <p data-part="blank-note" className="font-serif text-body-prose text-text-secondary">
          {cell.view.edited ? BLANK_NOT_SAVED_EDIT : BLANK_NOT_SAVED}
        </p>
      ) : null}
      {flags.length === 0 ? null : (
        <ul data-part="answer-flags" className="mt-1 font-mono text-row-meta text-text-secondary">
          {flags.map((line, index) => (
            <li key={index} id={flagId(index)}>
              {line.text}
              {line.quote === null ? null : (
                <code data-part="claim-quote" className="font-mono text-text-primary">
                  {line.quote}
                </code>
              )}
            </li>
          ))}
        </ul>
      )}
      {cell.view.draft_changed ? (
        <DraftChanged onReplace={() => void cell.takeDraft()} onDone={() => area.current?.focus()} />
      ) : null}
      {cell.saveError === null ? null : (
        <div className="mt-2">
          <InlineErrorBanner message={cell.saveError} onRetry={cell.retry} />
        </div>
      )}
      {cell.clearError === null ? null : (
        <div className="mt-2">
          <InlineErrorBanner message={cell.clearError} onRetry={() => void cell.takeDraft()} />
        </div>
      )}
      {copyError === null ? null : (
        <div className="mt-2">
          <InlineErrorBanner message={copyError} onRetry={copy} />
        </div>
      )}
      <div className="mt-2">
        <GhostButton label={COPY_FIELD} name={copyFieldName(answer.field)} onClick={copy} />
      </div>
    </div>
  );
}
