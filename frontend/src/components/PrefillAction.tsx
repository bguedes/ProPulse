import { useEffect, useId, useRef, useState } from "react";

import { flushAll } from "../answers/flush";
import { reasonOf } from "../api/http";
import type { PrefillApi, PrefillOutcome, PrefillReadiness } from "../api/prefill";
import {
  DECLINE_REASONS,
  EMPTY_FIELDS,
  emptyField,
  NOT_READY,
  nothingToTypeLine,
  PREFILL,
  PREFILL_NAME,
  PREFILLING,
  prefilledLine,
  prefillFailed,
  SKIP_REASONS,
  stoppedLine,
  TYPED_FIELDS,
  UNREACHED_FIELDS,
} from "../copy/prefill";
import { GHOST_BUTTON_CLASSES } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/** The one line an outcome reads as: typed and empty counts, a stop, or nothing to type. */
export function prefillLine(outcome: PrefillOutcome): string {
  const empty = (outcome.declined ?? []).length + (outcome.skipped ?? []).length;
  const typed = (outcome.filled ?? []).length;
  const status = outcome.status ?? null;
  if (status === null) return nothingToTypeLine(outcome.package_version, empty);
  if (status === "ok") return prefilledLine(outcome.package_version, typed, empty);
  return stoppedLine(outcome.package_version, status, typed, empty, (outcome.not_attempted ?? []).length);
}

/** Every field left empty, the driver's declines first, then the plan's skips, in words. */
export function emptyFields(outcome: PrefillOutcome): string[] {
  return [
    ...(outcome.declined ?? []).map((item) => emptyField(item.label, DECLINE_REASONS[item.reason])),
    ...(outcome.skipped ?? []).map((item) => emptyField(item.label, SKIP_REASONS[item.reason])),
  ];
}

/** The newer of two outcomes, by when each ended; either may be absent. */
export function newerOutcome(first: PrefillOutcome | null, second: PrefillOutcome | null): PrefillOutcome | null {
  if (first === null) return second;
  if (second === null) return first;
  return Date.parse(second.at) > Date.parse(first.at) ? second : first;
}

function FieldList({ heading, part, items }: { heading: string; part: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div data-part={part} className="mt-1">
      <p className="font-mono text-row-meta text-text-annotation">{heading}</p>
      <ul aria-label={heading.replace(/ :$/, "")} className="font-serif text-body-prose text-text-primary">
        {items.map((line, at) => (
          <li key={at}>{line}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The Brief's `Pré-remplir le formulaire` (story 6.5), beside Copy Package. Pressing it sends the
 * pending answer edits, then asks the server to freeze the package and fill the form from that
 * snapshot in a visible browser window, which is handed over: the app never submits. Disabled,
 * with the server's reason inline, when `readiness` is not `ready`; it stays focusable
 * (`aria-disabled`), so the reason is heard on keyboard focus. While the operation runs it is
 * busy. Then the newer of its own answer and `latest` (the Brief read) shows: one line naming what
 * was typed and what stayed empty, the fields typed and not reached when the driver stopped
 * early, and the fields left empty with their reasons; the line never says the form was sent. A
 * failed or timed-out request reads the Brief again (the server may have stored an outcome) and
 * never says nothing was typed; its retry is offered only while the action may run.
 * Nothing here decides whether the form may be filled: the server does.
 */
export function PrefillAction({
  displayNo,
  readiness,
  latest,
  api,
  onDone,
}: {
  displayNo: number;
  readiness: PrefillReadiness;
  /** The Application's latest outcome, from the Brief read. */
  latest: PrefillOutcome | null;
  api: PrefillApi;
  /** Reads the Brief again once a pre-fill answered (its package version may be new). */
  onDone?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<PrefillOutcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const live = useRef(true);
  const reasonId = useId();
  const blocked = readiness !== "ready";

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const press = (): void => {
    if (blocked || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    void (async () => {
      await flushAll();
      try {
        const answered = await api.prefill(displayNo);
        if (live.current) setOutcome(answered);
        onDone?.();
      } catch (err) {
        if (live.current) setError(prefillFailed(reasonOf(err)));
        onDone?.(); // the server may have stored an outcome: reading the Brief again shows it
      } finally {
        inFlight.current = false;
        if (live.current) setBusy(false);
      }
    })();
  };

  const shown = newerOutcome(outcome, latest);
  const reason = readiness === "ready" ? null : NOT_READY[readiness];
  const empties = shown === null ? [] : emptyFields(shown);
  return (
    <div data-part="prefill" className="flex flex-col items-start">
      <button
        type="button"
        data-part="prefill-action"
        aria-disabled={blocked || busy}
        aria-busy={busy}
        aria-label={busy ? PREFILLING : PREFILL_NAME}
        aria-describedby={reason === null ? undefined : reasonId}
        onClick={press}
        className={`${GHOST_BUTTON_CLASSES} aria-disabled:cursor-default aria-disabled:text-text-annotation`}
      >
        {busy ? PREFILLING : PREFILL}
      </button>
      {reason === null ? null : (
        <p id={reasonId} data-part="prefill-reason" className="mt-1 font-mono text-row-meta text-text-annotation">
          {reason}
        </p>
      )}
      {shown === null ? null : (
        <div data-part="prefill-outcome" className="mt-2 max-w-[var(--spacing-measure)]">
          <p role="status" className="font-mono text-row-meta text-text-primary">
            {prefillLine(shown)}
          </p>
          {shown.status !== null && shown.status !== undefined && shown.status !== "ok" ? (
            <FieldList heading={TYPED_FIELDS} part="prefill-typed" items={(shown.filled ?? []).map((item) => item.label)} />
          ) : null}
          {shown.status === "failed" && (shown.filled ?? []).length === 0 ? null : (
            <FieldList
              heading={UNREACHED_FIELDS}
              part="prefill-unreached"
              items={(shown.not_attempted ?? []).map((item) => item.label)}
            />
          )}
          <FieldList heading={EMPTY_FIELDS} part="prefill-empty" items={empties} />
        </div>
      )}
      {error === null ? null : (
        <div className="mt-2 max-w-[var(--spacing-measure)]">
          {blocked ? <InlineErrorBanner message={error} /> : <InlineErrorBanner message={error} onRetry={press} />}
        </div>
      )}
    </div>
  );
}
