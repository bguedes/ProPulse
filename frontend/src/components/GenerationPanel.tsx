import { type MouseEvent, type RefObject, useEffect, useId, useRef, useState } from "react";

import { reasonOf } from "../api/http";
import {
  END_EVENT,
  type GenerationApi,
  type JobEvent,
  type JobScope,
  type JobView,
  type OfferJob,
  packagePath,
  parseJobEvent,
  STREAM_CLOSED,
} from "../api/jobs";
import { flushAll } from "../answers/flush";
import type { GenerationReadiness } from "../api/offers";
import {
  ANSWERS_STALE_NOTICE,
  FOLLOW_AGAIN,
  FORCE_IGNORED,
  GENERATE_AGAIN,
  GENERATE_AGAIN_SECONDARY,
  JOINED_ANSWERS,
  JOINED_FULL,
  GENERATE_PACKAGE,
  GENERATION_QUEUED,
  GENERATION_RUNNING,
  generationDegraded,
  generationFailed,
  generationNotFollowed,
  generationNotStarted,
  answersDegraded,
  answersFailed,
  answersUnchecked,
  draftedAnswers,
  flaggedAnswers,
  keywordFlags,
  NO_REASON_GIVEN,
  OPEN_PACKAGE,
  OPEN_PACKAGE_WAITING,
  QUEUED_AFTER,
  PACKAGE_NOT_LINKED,
  PACKAGE_READY,
  REGENERATE_ANSWERS,
  REGENERATE_BUSY,
  regeneratedAnswers,
  SECTION_PACKAGE,
  STREAM_CLOSED_REASON,
  STREAM_RETRIES_REASON,
  toneFlags,
} from "../copy/offers";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { type FollowJob, type RegenerateAnswers, useFollowSlot } from "./RegenerateAnswers";
import { StartButton, type StartGate, useReadinessGate } from "./ReadinessGate";

/** How many static skeleton blocks stand for the sections being generated. */
export const SKELETON_BLOCKS = 3;
/** Consecutive stream errors, with no event between them, before the panel stops waiting. */
export const MAX_STREAM_ERRORS = 5;
const BLOCKS = Array.from({ length: SKELETON_BLOCKS }, (_, index) => index);

type Phase =
  | { kind: "idle" }
  | { kind: "reading"; jobId: string }
  | {
      kind: "generating";
      jobId: string;
      events: readonly JobEvent[];
      /** The line before the first event: queued, or running (a job picked up at reload). */
      waiting: string;
      forceIgnored: boolean;
      /** Moves on `Follow again`, so the stream is opened anew. */
      attempt: number;
      /** What the job followed redoes (story 9.2). */
      scope: JobScope;
      /** The scope of the job in flight a start joined, when it is not the one asked. */
      joined: JobScope | null;
      /** The start joined an overnight job and its own request runs right after it (9.4). */
      queuedAfter?: boolean;
    }
  | { kind: "ok"; job: JobView }
  | { kind: "ended"; job: JobView }
  | {
      kind: "lost";
      jobId: string;
      events: readonly JobEvent[];
      message: string;
      forceIgnored: boolean;
      attempt: number;
      scope: JobScope;
    };

type Generating = Extract<Phase, { kind: "generating" }>;
type Lost = Extract<Phase, { kind: "lost" }>;

function initialPhase(job: OfferJob | null | undefined): Phase {
  if (job === null || job === undefined) return { kind: "idle" };
  if (job.status === "finished") return { kind: "reading", jobId: job.job_id };
  return {
    kind: "generating",
    jobId: job.job_id,
    events: [],
    waiting: job.status === "queued" ? GENERATION_QUEUED : GENERATION_RUNNING,
    forceIgnored: false,
    attempt: 0,
    scope: job.scope ?? "full",
    joined: null,
  };
}

/** `events` with `event` appended, unless its `seq` is already there (a replay after a drop). */
function withEvent(events: readonly JobEvent[], event: JobEvent): readonly JobEvent[] {
  const last = events.at(-1)?.seq ?? 0;
  return event.seq <= last ? events : [...events, event];
}

/**
 * Where a job read once stands: its end state, or still running (followed again). An
 * answers-only job that ended `degraded` with answers stored (the claim check held back) is a
 * ready package, its note saying why; any other end that is not `ok` is the error banner.
 */
function settled(view: JobView, attempt: number, forceIgnored: boolean): Phase {
  if (view.status !== "finished") {
    return {
      kind: "generating",
      jobId: view.job_id,
      events: view.events,
      waiting: GENERATION_RUNNING,
      forceIgnored,
      attempt,
      scope: view.scope ?? "full",
      joined: null,
    };
  }
  const stored = view.scope === "answers" && view.result === "degraded" && view.summary.answers > 0;
  return view.result === "ok" || stored ? { kind: "ok", job: view } : { kind: "ended", job: view };
}

function endedMessage(job: JobView): string {
  const reason = job.reason ?? NO_REASON_GIVEN;
  return job.result === "degraded" ? generationDegraded(reason) : generationFailed(reason);
}

/** The answers' count: drafted, or (an answers-only job) drafted and kept, story 9.2. */
function answersCount(job: JobView): string | null {
  const summary = job.summary;
  if (job.scope === "answers") {
    return regeneratedAnswers(summary.answers_drafted ?? 0, summary.answers_kept ?? 0);
  }
  return summary.answers > 0 ? draftedAnswers(summary.answers) : null;
}

function flagsLine(job: JobView): string | null {
  const parts = [
    job.summary.tone_flags > 0 ? toneFlags(job.summary.tone_flags) : null,
    job.summary.keyword_flags > 0 ? keywordFlags(job.summary.keyword_flags) : null,
    answersCount(job),
    job.summary.answer_flags > 0 ? flaggedAnswers(job.summary.answer_flags) : null,
  ].filter((part): part is string => part !== null);
  return parts.length === 0 ? null : parts.join(" · ");
}

/**
 * Why the answers were not drafted, when the drafting ran and did not end ok; or that they
 * were drafted but not checked for invented claims (the check was held back); else `null`.
 */
function answersNote(job: JobView): string | null {
  const result = job.summary.answers_result;
  if (result === undefined || result === null || result === "ok") return null;
  const reason = job.summary.answers_reason ?? NO_REASON_GIVEN;
  if (job.summary.answers_unchecked > 0) return answersUnchecked(reason);
  return result === "degraded" ? answersDegraded(reason) : answersFailed(reason);
}

/** A new start's label: an answers-only job is started again as one (story 9.2). */
function startLabel(scope: JobScope): string {
  return scope === "answers" ? REGENERATE_ANSWERS : GENERATE_PACKAGE;
}

/** The one live line of the panel: the latest event while it runs, then how it ended. */
function liveLine(phase: Phase): string {
  switch (phase.kind) {
    case "generating":
      return phase.events.at(-1)?.annotation ?? phase.waiting;
    case "ok":
      return packagePath(phase.job.url) === null ? PACKAGE_NOT_LINKED : PACKAGE_READY;
    case "ended":
      return endedMessage(phase.job);
    case "lost":
      return generationNotFollowed(phase.message);
    default:
      return "";
  }
}

function Skeletons() {
  return (
    <div aria-hidden="true" data-testid="generation-skeleton" className="mt-3">
      {BLOCKS.map((block) => (
        <div key={block} data-skeleton-block="" className="mt-3">
          <div className="h-3 w-1/4 bg-surface-card" />
          <div className="mt-2 h-4 w-full bg-surface-card" />
          <div className="mt-1 h-4 w-5/6 bg-surface-card" />
        </div>
      ))}
    </div>
  );
}

function EarlierAnnotations({ phase }: { phase: Generating }) {
  const earlier = phase.events.slice(0, -1);
  return (
    <>
      {phase.forceIgnored ? (
        <p data-part="force-ignored" className="font-serif text-body-prose text-text-secondary">
          {FORCE_IGNORED}
        </p>
      ) : null}
      {phase.queuedAfter === true ? (
        <p data-part="queued-after" lang="fr" className="font-serif text-body-prose text-text-secondary">
          {QUEUED_AFTER}
        </p>
      ) : null}
      {phase.joined === null || phase.queuedAfter === true ? null : (
        <p data-part="joined-other-scope" lang="fr" className="font-serif text-body-prose text-text-secondary">
          {phase.joined === "full" ? JOINED_FULL : JOINED_ANSWERS}
        </p>
      )}
      {earlier.length === 0 ? null : (
        <ol data-part="earlier-annotations" className="mt-1 font-mono text-row-meta text-text-annotation">
          {earlier.map((event) => (
            <li key={event.seq}>{event.annotation}</li>
          ))}
        </ol>
      )}
    </>
  );
}

/** The browser's own navigation, as one object so a test can stand in for it. */
export const browserNavigation = {
  assign: (path: string): void => {
    window.location.assign(path);
  },
};

/** Leave for `path` in this tab. */
export function goTo(path: string): void {
  browserNavigation.assign(path);
}

/**
 * The package link (a package page path only). A click sends the pending answer edits first
 * (`flushAll`), then leaves, whether they were saved or not (a failure keeps its banner); a
 * click that opens another tab or window (a modifier, or the middle button through
 * `auxclick`) keeps the browser's own behaviour, the edits sent alongside. While the edits are
 * being sent the link is busy and says so; a second click meanwhile does not leave twice.
 */
export function PackageLink({
  path,
  navigate = goTo,
}: {
  path: string;
  navigate?: (path: string) => void;
}) {
  const [waiting, setWaiting] = useState(false);
  const flushing = useRef(false);
  const live = useRef(true);
  useEffect(
    () => () => {
      live.current = false;
    },
    [],
  );

  const flushThen = (then: () => void): void => {
    if (flushing.current) return;
    flushing.current = true;
    setWaiting(true);
    void flushAll().then(() => {
      flushing.current = false;
      if (live.current) setWaiting(false);
      then();
    });
  };

  const onClick = (event: MouseEvent<HTMLAnchorElement>): void => {
    const elsewhere =
      event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
    if (elsewhere) {
      flushThen(() => undefined);
      return;
    }
    event.preventDefault();
    if (flushing.current) return;
    flushThen(() => navigate(path));
  };

  return (
    <a
      href={path}
      aria-busy={waiting ? true : undefined}
      onClick={onClick}
      onAuxClick={() => flushThen(() => undefined)}
      className="font-mono text-masthead-meta text-text-primary underline"
    >
      {waiting ? OPEN_PACKAGE_WAITING : OPEN_PACKAGE}
    </a>
  );
}

/**
 * The starts under a ready package: `Generate again` (forced); while the answers are stale
 * (story 9.2), `Régénérer les réponses` first, under a line saying only the new or changed
 * questions are drafted, and `Generate again` second, saying it redoes the CV too.
 */
function PackageStarts({
  onAgain,
  onAnswers,
  answersStale,
  busy,
  waits,
}: {
  onAgain: () => void;
  onAnswers: () => void;
  answersStale: boolean;
  busy: boolean;
  waits: StartGate;
}) {
  if (!answersStale) {
    return <StartButton label={GENERATE_AGAIN} onClick={onAgain} busy={busy} gate={waits} />;
  }
  return (
    <div data-part="answers-stale" className="flex flex-col items-start gap-3">
      <p lang="fr" className="font-serif text-body-prose text-text-primary">
        {ANSWERS_STALE_NOTICE}
      </p>
      <StartButton label={REGENERATE_ANSWERS} onClick={onAnswers} busy={busy} gate={waits} />
      <div data-part="generate-again-secondary" className="flex flex-col items-start gap-1">
        <StartButton label={GENERATE_AGAIN} onClick={onAgain} busy={busy} gate={waits} />
        <p lang="fr" className="font-mono text-row-meta text-text-annotation">
          {GENERATE_AGAIN_SECONDARY}
        </p>
      </div>
    </div>
  );
}

function PackageReady({
  job,
  onAgain,
  onAnswers,
  answersStale,
  busy,
  navigate,
  showLink,
  waits,
}: {
  job: JobView;
  onAgain: () => void;
  onAnswers: () => void;
  answersStale: boolean;
  busy: boolean;
  navigate: (path: string) => void;
  showLink: boolean;
  /** Why a new generation waits (story 9.1): the button is disabled and says so. */
  waits: StartGate;
}) {
  const path = packagePath(job.url);
  const flags = flagsLine(job);
  const note = answersNote(job);
  return (
    <div data-part="package-ready" className="flex flex-col items-start gap-3">
      {path === null ? (
        <InlineErrorBanner message={PACKAGE_NOT_LINKED} />
      ) : showLink ? (
        <PackageLink path={path} navigate={navigate} />
      ) : null}
      {flags === null ? null : (
        <p data-part="package-flags" className="font-mono text-row-meta text-text-annotation">
          {flags}
        </p>
      )}
      {note === null ? null : (
        <p data-part="answers-note" className="font-serif text-body-prose text-text-secondary">
          {note}
        </p>
      )}
      <PackageStarts
        onAgain={onAgain}
        onAnswers={onAnswers}
        answersStale={answersStale}
        busy={busy}
        waits={waits}
      />
    </div>
  );
}

interface GenerationPanelProps {
  /** The hydrated Offer's number. */
  displayNo: number;
  /** Its latest job, as its detail carries it: followed when in flight, read when finished. */
  job: OfferJob | null | undefined;
  api: GenerationApi;
  /** Called once a job this panel followed has ended: the pane reads the Offer again. */
  onGenerated?: () => void;
  /** Leaves for the package page; the browser's own navigation unless a test hands another. */
  navigate?: (path: string) => void;
  /** Whether the ended job's package link shows here; the Brief moves it to its footer. */
  showPackageLink?: boolean;
  /** Told whether a job is being followed, so the Brief withholds its stamp meanwhile. */
  onRunningChange?: (running: boolean) => void;
  /**
   * Whether a generation may start, as the server derives it (story 9.1); absent, the buttons
   * are enabled and the server's refusal is shown as before. A view only: the server keeps its
   * own preconditions.
   */
  readiness?: GenerationReadiness | null | undefined;
  /** `Noter maintenant`'s call (`POST /api/offers/{ref}/score`); a test hands its own. */
  rescore?: (displayNo: number) => Promise<unknown>;
  /**
   * Whether an asked, unedited answer shows a stale draft (story 9.2, the Brief's
   * `answers_stale`): the ready package then offers `Régénérer les réponses` first.
   */
  answersStale?: boolean;
  /**
   * Set to this panel's `Régénérer les réponses` while it is mounted, so a refusal elsewhere in
   * the Brief (Copy Package, a pre-fill) starts the answers-only job here, where it is followed.
   */
  regenerateAnswers?: RefObject<RegenerateAnswers | null>;
  /** Where a press puts the answers-only job it started, for this panel to follow (9.5). */
  followJob?: RefObject<FollowJob | null>;
}

/**
 * The generation of a hydrated Offer's package (story 3.7B), in its detail pane; the Brief of
 * story 3.9 reuses it. Nothing starts on mount or on selection: only `Generate package` (or a
 * retry) posts a job, and a refused post keeps the panel as it was, the refusal beside it.
 * While a job runs, static skeleton blocks stand for its sections (no spinner, no dots, no
 * stamp), the earlier annotations are listed, and the panel's one polite live line (mounted for
 * its whole life) holds the latest; it then says how the job ended. The job is followed on its
 * server-sent event stream; a drop is reconnected by the browser from the last `seq`, and a
 * replayed event is skipped by `seq`. On the `end` event, on a stream the browser gave up, or
 * after `MAX_STREAM_ERRORS` failed reconnections, the job is read once: the package link (a
 * package page path only) with its flag counts and `Generate again` (forced), or an error
 * banner with the job's reason and a retry that starts a new job, not forced. A job in flight
 * when the pane opens (a reload) is followed, its annotations replayed; a finished one is read
 * once; a newer job seen on a re-read of the Offer is picked up while the panel is idle or
 * ended. Actions that remove the focused button move focus to the panel's heading. Once a job it
 * followed ends, `onGenerated` lets the pane read the Offer again (its new drafted answers);
 * the package link sends the pending answer edits (`flushAll`) before it leaves. While the
 * server's `readiness` says a start waits (story 9.1, `ReadinessGate`), every start button
 * (`Generate package`, `Generate again`, the retries) is disabled and its French reason is shown
 * under it, tied by `aria-describedby`: `Score en cours…` while scoring, during which the Offer is
 * read again every 5 s (at most 10 minutes) so the button enables itself with no reload; a
 * failed or parked Score names its reason and offers `Noter maintenant`. A refusal shown before
 * the readiness changed is cleared once it has. While `answersStale` (story 9.2), the ready
 * package offers `Régénérer les réponses` (`?scope=answers`: only the new or changed questions
 * are drafted, the CV untouched), and `Generate again` second; `regenerateAnswers` lets the
 * Brief's refusal banners start that same job here, under this panel's gate and busy state.
 * A start that joined a job of the other scope says so; an ended or lost answers-only job is
 * started again as one; its result line counts the answers drafted and kept.
 */
export function GenerationPanel({
  displayNo,
  job,
  api,
  onGenerated,
  navigate = goTo,
  showPackageLink = true,
  onRunningChange,
  readiness = null,
  rescore,
  answersStale = false,
  regenerateAnswers,
  followJob,
}: GenerationPanelProps) {
  const [phase, setPhase] = useState<Phase>(() => initialPhase(job));
  const [starting, setStarting] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);
  const titleId = useId();
  const gate: StartGate = useReadinessGate({ readiness, displayNo, refresh: onGenerated, rescore });
  // A refusal answered before the readiness changed is stale once it has (a 409 while scoring).
  const readinessState = readiness?.state ?? null;
  const shownState = useRef(readinessState);
  useEffect(() => {
    if (shownState.current === readinessState) return;
    shownState.current = readinessState;
    setRefusal(null);
  }, [readinessState]);
  const heading = useRef<HTMLHeadingElement>(null);
  const moveFocus = useRef(false);

  const act = (next: Phase): void => {
    moveFocus.current = true;
    setPhase(next);
  };

  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    heading.current?.focus();
  }, [phase]);

  /** A job was followed (or lost while followed) since the last end: its end asks for a re-read. */
  const followed = useRef(false);
  const generated = useRef(onGenerated);
  useEffect(() => {
    generated.current = onGenerated;
  }, [onGenerated]);
  useEffect(() => {
    if (phase.kind === "generating" || phase.kind === "lost") {
      followed.current = true;
      return;
    }
    if ((phase.kind === "ok" || phase.kind === "ended") && followed.current) {
      followed.current = false;
      generated.current?.();
    }
  }, [phase.kind]);

  // A start in flight or a job being read may end in a new package: no stamp meanwhile.
  const running =
    starting || phase.kind === "generating" || phase.kind === "lost" || phase.kind === "reading";
  const runningChange = useRef(onRunningChange);
  useEffect(() => {
    runningChange.current = onRunningChange;
  }, [onRunningChange]);
  useEffect(() => {
    runningChange.current?.(running);
  }, [running]);

  const jobKey = job === null || job === undefined ? null : `${job.job_id}:${job.status}`;
  const seenKey = useRef(jobKey);
  useEffect(() => {
    if (jobKey === seenKey.current) return;
    seenKey.current = jobKey;
    if (job === null || job === undefined || starting) return;
    setPhase((current) => {
      const other =
        current.kind === "idle" || (current.kind === "ended" && current.job.job_id !== job.job_id);
      return other ? initialPhase(job) : current;
    });
  }, [job, jobKey, starting]);

  /** One start at a time: a second request while one is in flight is refused, never sent. */
  const inFlight = useRef(false);
  const request = (force: boolean, scope: JobScope): Promise<string | null> => {
    if (inFlight.current) return Promise.resolve(REGENERATE_BUSY);
    inFlight.current = true;
    setStarting(true);
    return api.start(displayNo, force, scope).then(
      (started) => {
        inFlight.current = false;
        setStarting(false);
        setRefusal(null);
        const other = started.scope ?? "full";
        act({
          kind: "generating",
          jobId: started.job_id,
          events: [],
          waiting: GENERATION_QUEUED,
          forceIgnored: started.force_ignored,
          attempt: 0,
          scope: other,
          joined: !started.created && other !== scope ? other : null,
          queuedAfter: started.queued_after === true,
        });
        return null;
      },
      (err: unknown) => {
        inFlight.current = false;
        setStarting(false);
        const message = generationNotStarted(reasonOf(err));
        setRefusal(message);
        return message;
      },
    );
  };
  const start = (force: boolean, scope: JobScope = "full"): void => {
    void request(force, scope);
  };

  // The Brief's banners start the answers-only job through the panel that follows it, under the
  // panel's own gate and busy state: a request it would refuse is answered with the reason.
  const regenerateNow = (): Promise<string | null> => {
    if (gate.reason !== null) return Promise.resolve(gate.reason);
    if (phase.kind === "generating" || phase.kind === "reading") return Promise.resolve(REGENERATE_BUSY);
    return request(false, "answers");
  };
  const startRef = useRef(regenerateNow);
  useEffect(() => {
    startRef.current = regenerateNow;
  });
  useEffect(() => {
    if (regenerateAnswers === undefined) return undefined;
    const regenerate: RegenerateAnswers = () => startRef.current();
    regenerateAnswers.current = regenerate;
    return () => {
      if (regenerateAnswers.current === regenerate) regenerateAnswers.current = null;
    };
  }, [regenerateAnswers]);

  useFollowSlot(followJob, (jobId) =>
    act({ kind: "generating", jobId, events: [], waiting: GENERATION_QUEUED, forceIgnored: false, attempt: 0, scope: "answers", joined: null }),
  );

  const readingId = phase.kind === "reading" ? phase.jobId : null;
  useEffect(() => {
    if (readingId === null) return undefined;
    let live = true;
    api.read(readingId).then(
      (view) => {
        if (live) setPhase(settled(view, 0, false));
      },
      (err: unknown) => {
        if (!live) return;
        setPhase({
          kind: "lost",
          jobId: readingId,
          events: [],
          message: reasonOf(err),
          forceIgnored: false,
          attempt: 0,
          scope: job?.scope ?? "full",
        });
      },
    );
    return () => {
      live = false;
    };
  }, [api, readingId]);

  const followId = phase.kind === "generating" ? phase.jobId : null;
  const attempt = phase.kind === "generating" ? phase.attempt : 0;
  useEffect(() => {
    if (followId === null) return undefined;
    let live = true;
    let errors = 0;
    const stream = api.follow(followId);
    const update = (change: (current: Generating) => Phase): void => {
      setPhase((current) =>
        current.kind === "generating" && current.jobId === followId ? change(current) : current,
      );
    };
    const lose = (message: string): void => {
      update((current) => ({
        kind: "lost",
        jobId: current.jobId,
        events: current.events,
        message,
        forceIgnored: current.forceIgnored,
        attempt: current.attempt,
        scope: current.scope,
      }));
    };
    /** Stop following and read the job once: its end state, or `unended` when it runs on. */
    const readOnce = (unended: string): void => {
      stream.close();
      api.read(followId).then(
        (view) => {
          if (!live) return;
          if (view.status !== "finished") lose(unended);
          else update((current) => settled(view, attempt, current.forceIgnored));
        },
        (err: unknown) => {
          if (live) lose(reasonOf(err));
        },
      );
    };
    stream.onmessage = (message: MessageEvent) => {
      const event = parseJobEvent(message.data);
      if (event === null || !live) return;
      errors = 0;
      update((current) => ({ ...current, events: withEvent(current.events, event) }));
    };
    stream.addEventListener(END_EVENT, () => {
      if (live) readOnce(STREAM_CLOSED_REASON);
    });
    stream.onerror = () => {
      // An open stream that dropped is reconnected by the browser, from its last event id,
      // until it gives up or keeps failing in vain.
      if (!live) return;
      errors += 1;
      if (stream.readyState === STREAM_CLOSED) readOnce(STREAM_CLOSED_REASON);
      else if (errors >= MAX_STREAM_ERRORS) readOnce(STREAM_RETRIES_REASON);
    };
    return () => {
      live = false;
      stream.close();
    };
  }, [api, followId, attempt]);

  const followAgain = (lost: Lost): void => {
    act({
      kind: "generating",
      jobId: lost.jobId,
      events: lost.events,
      waiting: GENERATION_RUNNING,
      forceIgnored: lost.forceIgnored,
      attempt: lost.attempt + 1,
      scope: lost.scope,
      joined: null,
    });
  };

  const generating = phase.kind === "generating";
  return (
    <section
      aria-labelledby={titleId}
      data-part="generation-panel"
      className="mt-5 max-w-[var(--spacing-measure)]"
    >
      <h3
        id={titleId}
        ref={heading}
        tabIndex={-1}
        className="font-mono text-section-label text-text-annotation uppercase"
      >
        {SECTION_PACKAGE}
      </h3>
      <div className="mt-2">
        {refusal === null ? null : (
          <div className="mb-3">
            <InlineErrorBanner message={refusal} />
          </div>
        )}
        {phase.kind === "generating" ? <EarlierAnnotations phase={phase} /> : null}
        <p
          aria-live="polite"
          data-part="live-annotation"
          className={generating ? "mt-1 font-mono text-row-meta text-text-primary" : "sr-only"}
        >
          {liveLine(phase)}
        </p>
        {phase.kind === "generating" ? <Skeletons /> : null}
        {phase.kind === "idle" ? (
          <StartButton label={GENERATE_PACKAGE} onClick={() => start(false)} busy={starting} gate={gate} />
        ) : null}
        {phase.kind === "ok" ? (
          <PackageReady
            job={phase.job}
            onAgain={() => start(true)}
            onAnswers={() => start(false, "answers")}
            answersStale={answersStale}
            busy={starting}
            navigate={navigate}
            showLink={showPackageLink}
            waits={gate}
          />
        ) : null}
        {phase.kind === "ended" && gate.reason === null ? (
          <InlineErrorBanner
            message={endedMessage(phase.job)}
            onRetry={() => start(false, phase.job.scope ?? "full")}
          />
        ) : null}
        {phase.kind === "ended" && gate.reason !== null ? (
          <div className="flex flex-col items-start gap-3">
            <InlineErrorBanner message={endedMessage(phase.job)} />
            <StartButton
              label={startLabel(phase.job.scope ?? "full")}
              onClick={() => start(false, phase.job.scope ?? "full")}
              busy={starting}
              gate={gate}
            />
          </div>
        ) : null}
        {phase.kind === "lost" ? (
          <div className="flex flex-col items-start gap-3">
            <InlineErrorBanner
              message={generationNotFollowed(phase.message)}
              onRetry={() => followAgain(phase)}
              retryLabel={FOLLOW_AGAIN}
            />
            <StartButton
              label={startLabel(phase.scope)}
              onClick={() => start(false, phase.scope)}
              busy={starting}
              gate={gate}
            />
          </div>
        ) : null}
      </div>
    </section>
  );
}
