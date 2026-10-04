import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  ADAPTER_ORDER,
  ENSEMBLE_NOT_RUN,
  OVERRIDE_INPUTS_CHANGED,
  type EnsembleAdapter,
  type EnsembleApi,
  type EnsembleRunView,
  SERVER_ENSEMBLE,
} from "../api/ensemble";
import { ApiRequestError, reasonOf } from "../api/http";
import {
  adapterShort,
  CANDIDATES_LABEL,
  chooseCandidate,
  chooseInstead,
  chooseJudgePick,
  CLOSE_OVERLAY,
  ENSEMBLE_NOT_RUN_LEAD,
  ensembleCommand,
  ensembleNotRead,
  INSPECT_JUDGE,
  INSPECT_KEY,
  inputsChanged,
  JUDGE_PICK_LABEL,
  judgeOrder,
  noWinner,
  OVERLAY_LOADING,
  OVERLAY_TITLE,
  overrideNotRecorded,
  rationaleLine,
  READ_RUN_AGAIN,
  runLine,
  WINNER_LABEL,
  YOUR_CHOICE_LABEL,
} from "../copy/ensemble";
import { calendarDay } from "../copy/offers";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import type { ToastMessage } from "../copy/toast";
import { modalEscapeActive, useEscape } from "../keyboard/useEscape";
import { useToast } from "../toast/ToastProvider";
import { type CandidateSlot, type CardChoice, EnsembleCandidateCard } from "./EnsembleCandidateCard";
import { RerunControl, type RerunState, RerunStatus, useEnsembleRerun } from "./EnsembleRerun";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { localDate } from "./localDate";

/** The read of the latest run, once the overlay is open. */
type Reading = { kind: "loading" } | { kind: "error"; message: string } | { kind: "ready"; run: EnsembleRunView };

/** Each adapter's slot, in the fixed order `ats`, `recruiter`, `balanced`, whatever the run. */
export function candidateSlots(run: EnsembleRunView): CandidateSlot[] {
  return ADAPTER_ORDER.map((adapter): CandidateSlot => {
    const kept = run.survivors.find((view) => view.adapter === adapter);
    if (kept !== undefined) return { adapter, outcome: "kept", view: kept };
    const discarded = (run.discarded ?? []).find((view) => view.adapter === adapter);
    if (discarded !== undefined) return { adapter, outcome: "discarded", view: discarded };
    const dropped = run.dropped.find((view) => view.adapter === adapter);
    if (dropped !== undefined) return { adapter, outcome: "dropped", view: dropped };
    return { adapter, outcome: "absent" };
  });
}

/** `adapter`, only when it is a scored survivor of `run`. */
function survivor(run: EnsembleRunView, adapter: EnsembleAdapter | null | undefined): EnsembleAdapter | null {
  const named = adapter ?? null;
  return named !== null && run.survivors.some((view) => view.adapter === named) ? named : null;
}

/** The run's winner, only when it is a scored survivor. */
function winnerOf(run: EnsembleRunView): EnsembleAdapter | null {
  return survivor(run, run.winner);
}

/**
 * Who is selected and why (story 4.5): the Judge's winner, unless Bruno's live choice differs
 * from it, which then carries the selection while the Judge's card keeps its label.
 */
export interface Selection {
  judge: EnsembleAdapter | null;
  selected: EnsembleAdapter | null;
  overruled: boolean;
}

export function selectionOf(run: EnsembleRunView): Selection {
  const judge = winnerOf(run);
  const chosen = survivor(run, run.chosen);
  const selected = chosen ?? judge;
  return { judge, selected, overruled: chosen !== null && chosen !== judge };
}

/** A card's text label: the winner's, `Your choice` or `Judge's pick`; none for the others. */
function labelOf(adapter: EnsembleAdapter, { judge, selected, overruled }: Selection): string | null {
  if (adapter === selected) return overruled ? YOUR_CHOICE_LABEL : WINNER_LABEL;
  if (adapter === judge) return JUDGE_PICK_LABEL;
  return null;
}

/**
 * The toast confirming a choice: `You chose recruiter over the Judge's ATS.`, `Back to the
 * Judge's pick: ATS.`, or the reserved line when the Judge gave no pick.
 */
function choiceToast(chosen: EnsembleAdapter, judge: EnsembleAdapter | null): ToastMessage {
  if (judge === null) return "Override recorded";
  if (chosen === judge) return { kind: "judge-restored", judge: adapterShort(judge) };
  return { kind: "judge-overridden", chosen: adapterShort(chosen), judge: adapterShort(judge) };
}

/** A kept card's accessible name: over the Judge's pick, back to it, or plain without one. */
function chooseName(adapter: EnsembleAdapter, judge: EnsembleAdapter | null): string {
  if (judge === null) return chooseCandidate(adapter);
  return adapter === judge ? chooseJudgePick(adapter) : chooseInstead(adapter);
}

/** Why a choice was not recorded: changed inputs name the new run to make; else the server's reason. */
function refusalReason(err: unknown, displayNo: number): string {
  if (err instanceof ApiRequestError && err.code === OVERRIDE_INPUTS_CHANGED) return inputsChanged(displayNo);
  return reasonOf(err);
}

/** The header: the status and date, the missing winner, the rationale and the Judge's order. */
function RunHeader({ run }: { run: EnsembleRunView }) {
  const winner = winnerOf(run);
  const rationale = run.rationale ?? "";
  const order = run.judge_order ?? [];
  return (
    <div data-part="run-header" className="mt-3 flex flex-col gap-1">
      <p data-part="run-status" className="font-mono text-masthead-meta text-text-secondary">
        {runLine(run.status, calendarDay(localDate(run.created_at)))}
      </p>
      {winner === null ? (
        <p data-part="no-winner" className="font-serif text-body-prose text-text-primary">
          {noWinner(run.status, run.judge_failure ?? null)}
        </p>
      ) : null}
      {rationale === "" ? null : (
        <p data-part="rationale" className="font-serif text-body-prose text-text-primary">
          {rationaleLine(rationale)}
        </p>
      )}
      {order.length === 0 ? null : (
        <p data-part="judge-order" className="font-mono text-row-meta text-text-annotation">
          {judgeOrder(order)}
        </p>
      )}
    </div>
  );
}

/**
 * The three cards side by side, in the fixed order; the selected one carries the winner
 * treatment. With `onChoose`, each kept card is a button choosing it (story 4.5).
 */
function Candidates({
  run,
  labelId,
  onChoose,
  busy,
}: {
  run: EnsembleRunView;
  labelId: string;
  onChoose: ((adapter: EnsembleAdapter) => void) | null;
  /** A re-run is in flight: the cards are dimmed and offer no choice. */
  busy: boolean;
}) {
  const selection = selectionOf(run);
  const choiceFor = (slot: CandidateSlot): CardChoice | null => {
    if (onChoose === null || busy || slot.outcome !== "kept") return null;
    const { adapter } = slot;
    return {
      name: chooseName(adapter, selection.judge),
      pressed: adapter === selection.selected,
      onChoose: () => onChoose(adapter),
    };
  };
  return (
    <div className="mt-4">
      <p id={labelId} className="sr-only">
        {CANDIDATES_LABEL}
      </p>
      <div
        role="group"
        aria-labelledby={labelId}
        aria-busy={busy ? true : undefined}
        data-part="candidates"
        className="ensemble-candidates"
      >
        {candidateSlots(run).map((slot) => (
          <EnsembleCandidateCard
            key={slot.adapter}
            slot={slot}
            selected={slot.outcome === "kept" && slot.adapter === selection.selected}
            label={slot.outcome === "kept" ? labelOf(slot.adapter, selection) : null}
            choice={choiceFor(slot)}
          />
        ))}
      </div>
    </div>
  );
}

interface OverlayProps {
  reading: Reading;
  onClose: () => void;
  onRetry: () => void;
  /** Chooses a kept candidate (story 4.5); `null` when the overlay is read-only. */
  onChoose: ((adapter: EnsembleAdapter) => void) | null;
  /** Why the last choice was not recorded, or `null`. */
  chooseError: string | null;
  /** The re-run (story 4.6); `null` when the API cannot re-run. */
  rerun: RerunState | null;
}

/**
 * The deliberation overlay (story 4.4, EXPERIENCE.md Ensemble Candidate Comparison): an inline
 * panel hung under the Brief's sticky header, across the prose column (the margin column and
 * the rail beside it are not covered), at most 70% of the viewport tall and scrolling inside; a
 * complementary landmark named by its heading. Not a modal: no dialog role, no backdrop, no
 * `inert` or `aria-hidden` on the page, no focus trap; the prose under it is covered while it is
 * open, and stays in the accessibility tree. The cards sit three across, one per row below the
 * shared 1280×800 breakpoint (`.ensemble-candidates`). It slides
 * in (`.ensemble-overlay`), without motion under `prefers-reduced-motion`. The heading takes
 * focus on open; `Escape` or `Close` dismisses it. `Re-run Ensemble` (story 4.6) sits beside
 * `Close`; while it runs the cards are dimmed and offer no choice, a polite live line says so,
 * and a refused or failed re-run is the error banner over the run still shown.
 */
function Overlay({ reading, onClose, onRetry, onChoose, chooseError, rerun }: OverlayProps) {
  const titleId = useId();
  const candidatesId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <aside
      aria-labelledby={titleId}
      data-part="ensemble-overlay"
      className="ensemble-overlay absolute top-full right-0 left-0 z-20 max-h-[70vh] overflow-y-auto border border-rule bg-surface-base px-5 py-4"
    >
      <div className="flex items-baseline justify-between gap-4">
        <h3
          id={titleId}
          ref={heading}
          tabIndex={-1}
          className="font-mono text-section-label text-text-annotation uppercase"
        >
          {OVERLAY_TITLE}
        </h3>
        <div className="flex items-baseline gap-3">
          {rerun === null ? null : <RerunControl state={rerun} />}
          <GhostButton label={CLOSE_OVERLAY} onClick={onClose} part="close-overlay" />
        </div>
      </div>
      {rerun === null ? null : <RerunStatus busy={rerun.busy} />}
      {rerun === null || rerun.error === null ? null : (
        <div className="mt-3">
          <InlineErrorBanner
            message={rerun.error.message}
            {...(rerun.error.retry ? { onRetry: rerun.rerun } : {})}
          />
        </div>
      )}
      {reading.kind === "loading" ? (
        <p role="status" data-part="overlay-loading" className="mt-3 font-mono text-row-meta text-text-annotation">
          {OVERLAY_LOADING}
        </p>
      ) : null}
      {reading.kind === "error" ? (
        <div className="mt-3">
          <InlineErrorBanner message={reading.message} onRetry={onRetry} />
        </div>
      ) : null}
      {reading.kind === "ready" ? (
        <>
          <RunHeader run={reading.run} />
          {chooseError === null ? null : (
            <div className="mt-3">
              <InlineErrorBanner message={chooseError} onRetry={onRetry} retryLabel={READ_RUN_AGAIN} />
            </div>
          )}
          <Candidates
            run={reading.run}
            labelId={candidatesId}
            onChoose={onChoose}
            busy={rerun !== null && rerun.busy}
          />
        </>
      ) : null}
    </aside>
  );
}

const OPEN_KEY = INSPECT_KEY.toLowerCase();

/**
 * `Inspect Judge` and its overlay, for one Offer (key it by the Offer). The button, or `E` from
 * anywhere but a text entry (no modifier, no key repeat, no pending chord, no hold), opens the
 * overlay, which reads the latest stored run then, never before; `E` again, or the button,
 * closes it. `E` does nothing with Shift, Ctrl, Alt or Meta held, in a text entry, on a key
 * repeat, while a chord is pending, or while a modal (the cost cap modal) holds the keys. A failed
 * read is the error banner with a retry; `ensemble_not_run` closes the overlay and shows the reason
 * and the command beside the button, which stays enabled: a press reads again, so a run made
 * meanwhile shows, and a run still missing shows the reason again. Closing returns focus to the
 * button.
 *
 * The parent positions the overlay: it is absolutely placed under the nearest positioned
 * ancestor, the Brief header's content.
 */
export function EnsembleInspector({
  displayNo,
  api = SERVER_ENSEMBLE,
  onOverridden,
}: {
  displayNo: number;
  api?: EnsembleApi;
  /** Called once a choice is recorded or a re-run ends, so the Brief reads its CV again. */
  onOverridden?: () => void;
}) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [reading, setReading] = useState<Reading>({ kind: "loading" });
  const [chooseError, setChooseError] = useState<string | null>(null);
  // One choice in flight at a time: a press while one is pending does nothing.
  const choosing = useRef(false);
  const [notRun, setNotRun] = useState(false);
  // Moves on each "not run" answer, so the reason takes focus again on a repeated one.
  const [notRunTick, setNotRunTick] = useState(0);
  const opener = useRef<HTMLButtonElement>(null);
  const reasonRef = useRef<HTMLParagraphElement>(null);
  const reasonId = useId();
  // Each read takes a ticket; closing, or a newer read, voids the older answers.
  const ticket = useRef(0);

  const load = useCallback((): void => {
    ticket.current += 1;
    const mine = ticket.current;
    setChooseError(null);
    setReading({ kind: "loading" });
    api.latest(displayNo).then(
      (run) => {
        if (ticket.current !== mine) return;
        setNotRun(false);
        setReading({ kind: "ready", run });
      },
      (err: unknown) => {
        if (ticket.current !== mine) return;
        if (err instanceof ApiRequestError && err.code === ENSEMBLE_NOT_RUN) {
          ticket.current += 1;
          setOpen(false);
          setNotRun(true);
          setNotRunTick((tick) => tick + 1);
          return;
        }
        setReading({ kind: "error", message: ensembleNotRead(reasonOf(err)) });
      },
    );
  }, [api, displayNo]);

  const shown = reading.kind === "ready" ? reading.run : null;
  // A choice is offered only when the Brief can be read again after it: its CV changes.
  const override = onOverridden === undefined ? undefined : api.override;
  const choose = useCallback(
    (adapter: EnsembleAdapter): void => {
      if (override === undefined || onOverridden === undefined || shown === null || choosing.current) return;
      choosing.current = true;
      const mine = ticket.current;
      const judge = winnerOf(shown);
      setChooseError(null);
      override(displayNo, shown.run_id, adapter).then(
        (run) => {
          choosing.current = false;
          // Recorded: the Brief is read again and the toast confirms, even if the overlay closed.
          onOverridden();
          toast.show(choiceToast(adapter, judge));
          if (ticket.current === mine) setReading({ kind: "ready", run });
        },
        (err: unknown) => {
          choosing.current = false;
          const reason = refusalReason(err, displayNo);
          // Its overlay closed or read again meanwhile: no banner is left to say it.
          if (ticket.current !== mine) toast.show({ kind: "override-not-recorded", reason });
          else setChooseError(overrideNotRecorded(reason));
        },
      );
    },
    [override, shown, displayNo, onOverridden, toast],
  );

  // A re-run's new run replaces the one shown, voiding older reads; the Brief reads its CV again,
  // as an adopted winner may have changed it.
  const applyRerun = useCallback(
    (run: EnsembleRunView): void => {
      ticket.current += 1;
      setChooseError(null);
      setReading({ kind: "ready", run });
      onOverridden?.();
    },
    [onOverridden],
  );
  const rerun = useEnsembleRerun(displayNo, api, applyRerun, shown === null ? null : shown.run_id);
  const { readEstimate, clearError } = rerun;

  const show = useCallback((): void => {
    setOpen(true);
    clearError();
    load();
    readEstimate();
  }, [load, readEstimate, clearError]);

  const close = useCallback((): void => {
    ticket.current += 1;
    setOpen(false);
    opener.current?.focus();
  }, []);

  useEscape(close, open);

  useEffect(() => {
    if (notRunTick > 0) reasonRef.current?.focus();
  }, [notRunTick]);

  useEffect(() => {
    // Capture phase, like the field panel's `F`: runs before the chord listener settles a first key.
    const onKeyDown = (event: KeyboardEvent): void => {
      if (typeof event.key !== "string" || event.repeat || event.isComposing) return;
      if (event.key.toLowerCase() !== OPEN_KEY) return;
      if (event.defaultPrevented || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
      if (chordPending() || chordsHeld() || modalEscapeActive() || isEditable(event.target)) return;
      event.preventDefault();
      if (open) close();
      else show();
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [open, show, close]);

  return (
    <>
      <div data-part="ensemble-inspect" className="mt-3 flex flex-wrap items-baseline gap-3">
        <GhostButton
          label={INSPECT_JUDGE}
          onClick={() => (open ? close() : show())}
          buttonRef={opener}
          keyShortcuts={INSPECT_KEY}
          describedBy={notRun ? reasonId : undefined}
          part="inspect-judge"
        />
        {notRun ? (
          <p
            id={reasonId}
            ref={reasonRef}
            tabIndex={-1}
            data-part="inspect-reason"
            className="font-serif text-body-prose text-text-secondary"
          >
            {ENSEMBLE_NOT_RUN_LEAD} <code className="font-mono text-masthead-meta text-text-primary">{ensembleCommand(displayNo)}</code>
          </p>
        ) : null}
      </div>
      {open ? (
        <Overlay
          reading={reading}
          onClose={close}
          onRetry={load}
          onChoose={override === undefined ? null : choose}
          chooseError={chooseError}
          rerun={rerun.available ? rerun : null}
        />
      ) : null}
    </>
  );
}
