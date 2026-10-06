import { type RefObject, useEffect, useRef, useState } from "react";

import { REGENERATE_ANSWERS, REGENERATE_REQUESTED } from "../copy/offers";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/**
 * Starts the answers-only job (story 9.2) through the generation panel, which follows it.
 * Resolves `null` once the job started (or joined the one in flight), else the sentence saying
 * why it did not: the panel's gate, a start already in flight, or the server's refusal.
 */
export type RegenerateAnswers = () => Promise<string | null>;

/** Follows a job another action started (story 9.5: a press's answers-only job), by its id. */
export type FollowJob = (jobId: string) => void;

/** Puts `follow` in `slot` while mounted: the generation panel follows what a press started. */
export function useFollowSlot(slot: RefObject<FollowJob | null> | undefined, follow: FollowJob): void {
  const latest = useRef(follow);
  useEffect(() => {
    latest.current = follow;
  });
  useEffect(() => {
    if (slot === undefined) return undefined;
    const registered: FollowJob = (jobId) => latest.current(jobId);
    slot.current = registered;
    return () => {
      if (slot.current === registered) slot.current = null;
    };
  }, [slot]);
}

export interface Regeneration {
  /** Ask for the job; ignored while a request is in flight. */
  press: () => void;
  /** A request is in flight. */
  starting: boolean;
  /** Why the last request did not start a job; `null` otherwise. */
  refused: string | null;
}

/** One `Régénérer les réponses` request at a time, its progress and its refusal kept. */
export function useRegeneration(regenerate: RegenerateAnswers, onStarted?: () => void): Regeneration {
  const [starting, setStarting] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const inFlight = useRef(false);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const press = (): void => {
    if (inFlight.current) return;
    inFlight.current = true;
    setStarting(true);
    setRefused(null);
    void regenerate().then((reason) => {
      inFlight.current = false;
      if (!live.current) return;
      setStarting(false);
      if (reason === null) onStarted?.();
      else setRefused(reason);
    });
  };
  return { press, starting, refused };
}

/** The request's progress or refusal, as one line under the action that made it. */
export function RegenerationState({ regeneration }: { regeneration: Regeneration }) {
  if (regeneration.starting) {
    return (
      <p role="status" data-part="regenerate-starting" lang="fr" className="mt-1 font-mono text-row-meta text-text-annotation">
        {REGENERATE_REQUESTED}
      </p>
    );
  }
  if (regeneration.refused === null) return null;
  return (
    <div data-part="regenerate-refused" className="mt-2">
      <InlineErrorBanner message={regeneration.refused} />
    </div>
  );
}

/**
 * A refusal whose remedy is `Régénérer les réponses` (Copy Package or a pre-fill refused
 * `answers_stale`): the banner, its button, then the request's progress, and its refusal, until
 * the start resolves; `onStarted` clears the banner once the job is under way.
 */
export function RegenerateBanner({
  message,
  regenerate,
  onStarted,
}: {
  message: string;
  regenerate: RegenerateAnswers;
  onStarted: () => void;
}) {
  const regeneration = useRegeneration(regenerate, onStarted);
  return (
    <div data-part="regenerate-banner">
      {regeneration.starting ? (
        <InlineErrorBanner message={message} />
      ) : (
        <InlineErrorBanner message={message} onRetry={regeneration.press} retryLabel={REGENERATE_ANSWERS} />
      )}
      <RegenerationState regeneration={regeneration} />
    </div>
  );
}

/** The inline `Régénérer les réponses` of a line (a form read whose questions changed). */
export function RegenerateAction({ regenerate }: { regenerate: RegenerateAnswers }) {
  const regeneration = useRegeneration(regenerate);
  return (
    <div data-part="regenerate-action" className="mt-1">
      <GhostButton label={REGENERATE_ANSWERS} onClick={regeneration.press} disabled={regeneration.starting} />
      <RegenerationState regeneration={regeneration} />
    </div>
  );
}
