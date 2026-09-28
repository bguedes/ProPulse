/**
 * The first-run state (story 2.8): the gate report, the CV import and the one-time welcome.
 *
 * - The server decides every check. The client only reads `GET /api/gate`: on mount; on
 *   `Check again`; when the window regains focus; and every 5 s while a check fails or the
 *   gate could not be read (never faster than the gate's own TTL). Only the latest read's
 *   answer is applied.
 * - Onboarding is complete when the gate is green and a CV version exists (`first_run`); when
 *   the store gave no `first_run`, a green gate is enough. Until then the panels are shown.
 * - A failed read keeps the last report; with none yet, the surface says ProPulse did not
 *   answer.
 * - The CV import runs from the CV panel: import (a held draft and its summary), then confirm
 *   or discard. A failure is kept for the panel to show inline; the panel stays actionable. A
 *   draft the server no longer holds (`draft_not_found`) offers Import again.
 *   A confirmation re-reads the gate.
 * - The welcome line shows once: when onboarding completes after the panels were shown in this
 *   session and `ui.welcomed` is not true. It is then recorded (`ui.welcomed = true`); a failed
 *   write is ignored and the line still shows. A launch already complete shows no panels and
 *   records nothing.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  type ConfirmResult,
  confirmImport,
  type DraftStarted,
  discardImport,
  startImport,
} from "../api/cv";
import { type GateData, readGate } from "../api/gate";
import { ApiRequestError, type Fetcher, reasonOf } from "../api/http";
import { saveWelcomed } from "../api/settings";
import { confirmFailed, discardFailed, importFailed } from "../copy/onboarding";

/** How often the gate is re-read while a check fails: never faster. */
export const GATE_REFRESH_MS = 5_000;

export interface OnboardingApi {
  readGate: () => Promise<GateData>;
  startImport: () => Promise<DraftStarted>;
  confirmImport: (draftId: string) => Promise<ConfirmResult>;
  discardImport: (draftId: string) => Promise<void>;
  saveWelcomed: () => Promise<void>;
  /** A report already known at mount, so the first render needs no read; it is re-read. */
  initial?: GateData;
}

/** The API over `fetcher`: the requests the first-run panels send. */
export function onboardingApi(fetcher: Fetcher): OnboardingApi {
  return {
    readGate: () => readGate(fetcher),
    startImport: () => startImport(fetcher),
    confirmImport: (draftId) => confirmImport(draftId, fetcher),
    discardImport: (draftId) => discardImport(draftId, fetcher),
    saveWelcomed: () => saveWelcomed(fetcher),
  };
}

export const SERVER_ONBOARDING: OnboardingApi = onboardingApi((input, init) => fetch(input, init));

export type ImportState =
  | { kind: "idle" }
  | { kind: "importing" }
  | { kind: "draft"; draft: DraftStarted }
  | { kind: "confirming"; draft: DraftStarted }
  | { kind: "discarding"; draft: DraftStarted }
  | { kind: "confirmed"; version: number };

export interface CvImport {
  state: ImportState;
  /** The failure to show inline, worded for the panel. */
  error: string | null;
  start: () => void;
  confirm: () => void;
  discard: () => void;
}

export type Phase = "loading" | "onboarding" | "ready";

export interface OnboardingState {
  phase: Phase;
  gate: GateData | null;
  gateError: string | null;
  /** The `First run` heading and intro: only while the welcome was never shown. */
  framing: boolean;
  checkAgain: () => void;
  cv: CvImport;
  welcome: boolean;
  dismissWelcome: () => void;
}

/** Whether onboarding is complete: green, and a CV version when the store says. */
export function isComplete(gate: GateData): boolean {
  return gate.green && (gate.first_run === null || gate.first_run.cv_version !== null);
}

function phaseOf(gate: GateData | null, gateError: string | null): Phase {
  if (gate === null) return gateError === null ? "loading" : "onboarding";
  return isComplete(gate) ? "ready" : "onboarding";
}

function failing(gate: GateData | null, gateError: string | null): boolean {
  return gateError !== null || (gate?.checks.some((check) => check.outcome === "fail") ?? false);
}

/** The error code of a draft the server no longer holds (it restarted, or the draft expired). */
export const DRAFT_NOT_FOUND = "draft_not_found";

/** After a failed confirm or discard: Import again when the draft is gone, else keep it. */
function afterDraftFailure(err: unknown, draft: DraftStarted): ImportState {
  const gone = err instanceof ApiRequestError && err.code === DRAFT_NOT_FOUND;
  return gone ? { kind: "idle" } : { kind: "draft", draft };
}

/** The import's draft actions; kept apart so the hook stays small. */
function useCvImport(api: OnboardingApi, reread: () => void, live: { current: boolean }): CvImport {
  const [state, setState] = useState<ImportState>({ kind: "idle" });
  const [error, setError] = useState<string | null>(null);
  const draft = state.kind === "draft" ? state.draft : null;

  const start = useCallback(() => {
    setError(null);
    setState({ kind: "importing" });
    Promise.resolve()
      .then(() => api.startImport())
      .then(
        (started) => {
          if (live.current) setState({ kind: "draft", draft: started });
        },
        (err: unknown) => {
          if (!live.current) return;
          setState({ kind: "idle" });
          setError(importFailed(reasonOf(err)));
        },
      );
  }, [api, live]);

  const confirm = useCallback(() => {
    if (draft === null) return;
    setError(null);
    setState({ kind: "confirming", draft });
    Promise.resolve()
      .then(() => api.confirmImport(draft.draft_id))
      .then(
        (result) => {
          if (!live.current) return;
          setState({ kind: "confirmed", version: result.version });
          reread();
        },
        (err: unknown) => {
          if (!live.current) return;
          setState(afterDraftFailure(err, draft));
          setError(confirmFailed(reasonOf(err)));
        },
      );
  }, [api, draft, live, reread]);

  const discard = useCallback(() => {
    if (draft === null) return;
    setError(null);
    setState({ kind: "discarding", draft });
    Promise.resolve()
      .then(() => api.discardImport(draft.draft_id))
      .then(
        () => {
          if (live.current) setState({ kind: "idle" });
        },
        (err: unknown) => {
          if (!live.current) return;
          setState(afterDraftFailure(err, draft));
          setError(discardFailed(reasonOf(err)));
        },
      );
  }, [api, draft, live]);

  return { state, error, start, confirm, discard };
}

export function useOnboarding(api: OnboardingApi = SERVER_ONBOARDING): OnboardingState {
  const [gate, setGate] = useState<GateData | null>(api.initial ?? null);
  const [gateError, setGateError] = useState<string | null>(null);
  const [welcome, setWelcome] = useState(false);
  const live = useRef(true);
  const reads = useRef(0);
  const panelsShown = useRef(false);
  const welcomed = useRef(false);

  const checkAgain = useCallback(() => {
    reads.current += 1;
    const read = reads.current;
    Promise.resolve()
      .then(() => api.readGate())
      .then(
        (loaded) => {
          if (!live.current || reads.current !== read) return;
          setGate(loaded);
          setGateError(null);
        },
        (err: unknown) => {
          if (live.current && reads.current === read) setGateError(reasonOf(err));
        },
      );
  }, [api]);

  useEffect(() => {
    live.current = true;
    checkAgain();
    window.addEventListener("focus", checkAgain);
    return () => {
      live.current = false;
      window.removeEventListener("focus", checkAgain);
    };
  }, [checkAgain]);

  const phase = phaseOf(gate, gateError);
  const red = phase === "onboarding" && failing(gate, gateError);
  useEffect(() => {
    if (!red) return undefined;
    const tick = setInterval(checkAgain, GATE_REFRESH_MS);
    return () => clearInterval(tick);
  }, [red, checkAgain]);

  if (phase === "onboarding" && gate !== null) panelsShown.current = true;
  useEffect(() => {
    if (phase !== "ready" || gate === null || welcomed.current || !panelsShown.current) return;
    if (gate.first_run?.welcomed !== false) return;
    welcomed.current = true;
    setWelcome(true);
    Promise.resolve()
      .then(() => api.saveWelcomed())
      .catch(() => {
        // The line shows anyway; at worst it shows once more after a later first run.
      });
  }, [api, gate, phase]);

  const cv = useCvImport(api, checkAgain, live);
  const dismissWelcome = useCallback(() => setWelcome(false), []);
  const framing = gate?.first_run?.welcomed === false;

  return { phase, gate, gateError, framing, checkAgain, cv, welcome, dismissWelcome };
}
