import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  ADAPTER_ORDER,
  ENSEMBLE_NOT_RUN,
  type EnsembleApi,
  type EnsembleRunView,
  SERVER_ENSEMBLE,
} from "../api/ensemble";
import { ApiRequestError, reasonOf } from "../api/http";
import {
  CANDIDATES_LABEL,
  CLOSE_OVERLAY,
  ENSEMBLE_NOT_RUN_LEAD,
  ensembleCommand,
  ensembleNotRead,
  INSPECT_JUDGE,
  INSPECT_KEY,
  judgeOrder,
  noWinner,
  OVERLAY_LOADING,
  OVERLAY_TITLE,
  rationaleLine,
  runLine,
} from "../copy/ensemble";
import { calendarDay } from "../copy/offers";
import { chordPending, chordsHeld, isEditable } from "../keyboard/chords";
import { modalEscapeActive, useEscape } from "../keyboard/useEscape";
import { type CandidateSlot, EnsembleCandidateCard } from "./EnsembleCandidateCard";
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

/** The run's winner, only when it is a scored survivor. */
function winnerOf(run: EnsembleRunView): string | null {
  const winner = run.winner ?? null;
  return winner !== null && run.survivors.some((view) => view.adapter === winner) ? winner : null;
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

/** The three cards side by side, in the fixed order; the winner's carries the winner treatment. */
function Candidates({ run, labelId }: { run: EnsembleRunView; labelId: string }) {
  const winner = winnerOf(run);
  return (
    <div className="mt-4">
      <p id={labelId} className="sr-only">
        {CANDIDATES_LABEL}
      </p>
      <div role="group" aria-labelledby={labelId} data-part="candidates" className="ensemble-candidates">
        {candidateSlots(run).map((slot) => (
          <EnsembleCandidateCard
            key={slot.adapter}
            slot={slot}
            winner={slot.outcome === "kept" && slot.adapter === winner}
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
 * focus on open; `Escape` or `Close` dismisses it.
 */
function Overlay({ reading, onClose, onRetry }: OverlayProps) {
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
        <GhostButton label={CLOSE_OVERLAY} onClick={onClose} part="close-overlay" />
      </div>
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
          <Candidates run={reading.run} labelId={candidatesId} />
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
export function EnsembleInspector({ displayNo, api = SERVER_ENSEMBLE }: { displayNo: number; api?: EnsembleApi }) {
  const [open, setOpen] = useState(false);
  const [reading, setReading] = useState<Reading>({ kind: "loading" });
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

  const show = useCallback((): void => {
    setOpen(true);
    load();
  }, [load]);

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
      {open ? <Overlay reading={reading} onClose={close} onRetry={load} /> : null}
    </>
  );
}
