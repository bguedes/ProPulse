import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import { reasonOf } from "../api/http";
import { type GenerationReadiness, scoreOffer } from "../api/offers";
import { canScoreNow, generationWaits, SCORE_NOW, SCORE_NOW_BUSY, scoreNotRun } from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/** How often the detail is read again while its Score is pending (story 9.1). */
export const READINESS_POLL_MS = 5_000;
/** How long the pane keeps reading it again before leaving it to the list's own refresh. */
export const READINESS_POLL_LIMIT_MS = 10 * 60_000;

/** Why a start waits, from the server's readiness, the id of the line that says it, and its action. */
export interface StartGate {
  reason: string | null;
  id: string;
  /** `Noter maintenant` after a failed or parked Score; `null` otherwise. */
  action: ReactNode;
}

/**
 * While the readiness says `scoring`, read the Offer again every `READINESS_POLL_MS`, for at
 * most `READINESS_POLL_LIMIT_MS`: the button enables itself once the Score lands, with no
 * reload. It stops once the state changes, or when the panel unmounts (another Offer picked).
 */
function useScoringPoll(scoring: boolean, refresh: (() => void) | undefined): void {
  const latest = useRef(refresh);
  useEffect(() => {
    latest.current = refresh;
  }, [refresh]);
  useEffect(() => {
    if (!scoring) return undefined;
    const started = Date.now();
    const timer = setInterval(() => {
      if (Date.now() - started >= READINESS_POLL_LIMIT_MS) {
        clearInterval(timer);
        return;
      }
      latest.current?.();
    }, READINESS_POLL_MS);
    return () => clearInterval(timer);
  }, [scoring]);
}

/** `Noter maintenant`: scores the Offer now, then reads it again, a refusal shown under it. */
function ScoreNow({
  displayNo,
  rescore,
  refresh,
  state,
}: {
  displayNo: number;
  rescore: (displayNo: number) => Promise<unknown>;
  refresh: (() => void) | undefined;
  state: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);
  useEffect(
    () => () => {
      live.current = false;
    },
    [],
  );
  useEffect(() => setError(null), [state]);
  const press = (): void => {
    setBusy(true);
    setError(null);
    rescore(displayNo).then(
      () => {
        if (live.current) setBusy(false);
        refresh?.();
      },
      (err: unknown) => {
        if (!live.current) return;
        setBusy(false);
        setError(scoreNotRun(reasonOf(err)));
        refresh?.(); // a cap refusal parks it: the reason shown follows
      },
    );
  };
  return (
    <div data-part="score-now" className="mt-3 flex flex-col items-start gap-3">
      <GhostButton label={busy ? SCORE_NOW_BUSY : SCORE_NOW} onClick={press} disabled={busy} />
      {error === null ? null : <InlineErrorBanner message={error} />}
    </div>
  );
}

/**
 * The generation's gate (story 9.1), from the server's readiness, rendered and never
 * re-derived: the French reason a start waits, its `Noter maintenant` after a failed or parked
 * Score, and the bounded re-read while the Score is pending.
 */
export function useReadinessGate({
  readiness,
  displayNo,
  refresh,
  rescore = scoreOffer,
}: {
  readiness: GenerationReadiness | null | undefined;
  displayNo: number;
  refresh: (() => void) | undefined;
  rescore?: ((displayNo: number) => Promise<unknown>) | undefined;
}): StartGate {
  const id = useId();
  const state = readiness?.state ?? "unknown";
  useScoringPoll(state === "scoring", refresh);
  const action = canScoreNow(readiness) ? (
    <ScoreNow displayNo={displayNo} rescore={rescore} refresh={refresh} state={state} />
  ) : null;
  return { reason: generationWaits(readiness, displayNo), id, action };
}

/**
 * A button that starts a generation: disabled, with the reason tied by `aria-describedby`,
 * while the server's readiness says it waits; the reason is French, its action under it.
 */
export function StartButton({
  label,
  onClick,
  busy,
  gate,
}: {
  label: string;
  onClick: () => void;
  busy: boolean;
  gate: StartGate;
}) {
  if (gate.reason === null) return <GhostButton label={label} onClick={onClick} disabled={busy} />;
  return (
    <div data-part="generation-waits">
      <GhostButton label={label} onClick={onClick} disabled describedBy={gate.id} />
      <p id={gate.id} lang="fr" className="mt-2 font-serif text-body-prose text-text-secondary">
        {gate.reason}
      </p>
      {gate.action}
    </div>
  );
}
