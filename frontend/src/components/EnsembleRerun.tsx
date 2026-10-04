/**
 * The Ensemble's re-run (story 4.6), in the deliberation overlay's header.
 *
 * `useEnsembleRerun` holds the estimate and the re-run in flight. The estimate is read when the
 * overlay opens (`readEstimate`), and again after every re-run, successful or not, since the
 * month's spend may have moved; a failed read leaves the control usable, its name saying the
 * estimate is unavailable. `rerun` sends one re-run at a time: a press while one is in flight
 * does nothing. A new run is handed to `onRerun`. A refusal or a failure keeps the previous run
 * on screen and becomes the error banner, with a retry except for the cost cap, whose modal the
 * shared HTTP layer opens. A re-run whose answer never came (a timeout, the app unreachable) may
 * still have finished: the latest stored run is read again, and shown when it is a new one;
 * otherwise the banner says the re-run is not confirmed. `clearError` drops the banner (the
 * overlay calls it on open); a new Offer drops it too.
 *
 * `RerunControl` is the `Re-run Ensemble` primary button: its accessible name states the
 * estimate against what is left of the cap; disabled and busy while the re-run runs. It is
 * reached with Tab; it has no shortcut. `RerunStatus` is the generating state's live line.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import type { EnsembleApi, EnsembleRunView } from "../api/ensemble";
import { ApiRequestError, COST_CAP_EXCEEDED, reasonOf } from "../api/http";
import {
  RERUN_LABEL,
  RERUNNING,
  type RerunCost,
  rerunFailed,
  rerunName,
  rerunUnconfirmed,
} from "../copy/ensemble";
import { PrimaryButton } from "./PrimaryButton";

/** The estimate, as the control's name needs it. */
export type EstimateState = { kind: "loading" } | { kind: "ready"; cost: RerunCost } | { kind: "unavailable" };

/** Why the last re-run did not give a new run; `retry` when trying again makes sense. */
export interface RerunError {
  message: string;
  retry: boolean;
}

export interface RerunState {
  /** Whether the API can re-run at all; without it, no control is shown. */
  available: boolean;
  estimate: EstimateState;
  busy: boolean;
  error: RerunError | null;
  readEstimate: () => void;
  rerun: () => void;
  clearError: () => void;
}

/** The failures after which the re-run may still have run: its answer was lost on the way. */
const LOST_ANSWER: ReadonlySet<string> = new Set(["timeout", "unreachable"]);

function lostAnswer(err: unknown): boolean {
  return err instanceof ApiRequestError && LOST_ANSWER.has(err.code);
}

export function useEnsembleRerun(
  displayNo: number,
  api: EnsembleApi,
  onRerun: (run: EnsembleRunView) => void,
  shownRunId: string | null,
): RerunState {
  const [estimate, setEstimate] = useState<EstimateState>({ kind: "loading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<RerunError | null>(null);
  const inFlight = useRef(false);
  const live = useRef(true);
  // Only the latest estimate read is applied.
  const reads = useRef(0);
  // The run on screen when the re-run was sent, to tell a new one from it.
  const shown = useRef(shownRunId);
  shown.current = shownRunId;
  const { estimate: readCost, rerun: send, latest } = api;

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  useEffect(() => {
    setError(null);
  }, [displayNo]);

  const clearError = useCallback((): void => setError(null), []);

  const readEstimate = useCallback((): void => {
    reads.current += 1;
    const mine = reads.current;
    if (readCost === undefined) {
      setEstimate({ kind: "unavailable" });
      return;
    }
    setEstimate({ kind: "loading" });
    readCost(displayNo).then(
      (view) => {
        if (!live.current || reads.current !== mine) return;
        setEstimate({
          kind: "ready",
          cost: {
            projectedMicroEur: view.projected_micro_eur,
            remainingMicroEur: view.remaining_micro_eur,
            local: view.local,
            breachesCap: view.breaches_cap,
          },
        });
      },
      () => {
        if (live.current && reads.current === mine) setEstimate({ kind: "unavailable" });
      },
    );
  }, [readCost, displayNo]);

  const settle = useCallback((): void => {
    inFlight.current = false;
    setBusy(false);
    readEstimate();
  }, [readEstimate]);

  /** The answer was lost: show the latest stored run when it is a new one, else say so. */
  const recover = useCallback(
    (err: unknown, before: string | null): void => {
      const reason = reasonOf(err);
      latest(displayNo).then(
        (run) => {
          if (!live.current) return;
          settle();
          if (run.run_id !== before) onRerun(run);
          else setError({ message: rerunUnconfirmed(reason), retry: true });
        },
        () => {
          if (!live.current) return;
          settle();
          setError({ message: rerunFailed(reason), retry: true });
        },
      );
    },
    [latest, displayNo, onRerun, settle],
  );

  const rerun = useCallback((): void => {
    if (send === undefined || inFlight.current) return;
    inFlight.current = true;
    const before = shown.current;
    setBusy(true);
    setError(null);
    send(displayNo).then(
      (run) => {
        if (!live.current) return;
        settle();
        onRerun(run);
      },
      (err: unknown) => {
        if (!live.current) return;
        if (lostAnswer(err)) {
          recover(err, before);
          return;
        }
        settle();
        const capped = err instanceof ApiRequestError && err.code === COST_CAP_EXCEEDED;
        setError({ message: rerunFailed(reasonOf(err)), retry: !capped });
      },
    );
  }, [send, displayNo, onRerun, settle, recover]);

  return { available: send !== undefined, estimate, busy, error, readEstimate, rerun, clearError };
}

/** The control's accessible name for this estimate. */
export function rerunNameOf(estimate: EstimateState): string {
  if (estimate.kind === "loading") return rerunName(null, true);
  return rerunName(estimate.kind === "ready" ? estimate.cost : null);
}

/** `Re-run Ensemble`: its name states the estimate; disabled and busy while the re-run runs. */
export function RerunControl({ state }: { state: RerunState }) {
  return (
    <PrimaryButton
      label={RERUN_LABEL}
      accessibleName={rerunNameOf(state.estimate)}
      onClick={state.rerun}
      busy={state.busy}
      disabled={state.busy}
      part="rerun-ensemble"
    />
  );
}

/** The generating state's polite live line: always mounted, so its text is announced. */
export function RerunStatus({ busy }: { busy: boolean }) {
  return (
    <p aria-live="polite" data-part="rerun-status" className="mt-3 font-mono text-row-meta text-text-annotation">
      {busy ? RERUNNING : ""}
    </p>
  );
}
