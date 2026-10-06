import { useEffect, useId, useRef, useState } from "react";

import { flushAll } from "../answers/flush";
import { ApiRequestError, reasonOf } from "../api/http";
import type { FormRead } from "../api/formRead";
import type { PrefillApi, PrefillOutcome, PrefillReadiness, PrefillReview, PrefillStep } from "../api/prefill";
import {
  acknowledgeFailed,
  DECLINED_GROUP,
  FORM_CHANGED_AGAIN,
  noneTypedNotice,
  pageActedNotice,
  partialNotice,
  RETRY_ACTION,
  SKIPPED_GROUP,
  storedStamp,
  UNKNOWN_GROUP,
  UNKNOWN_REASON,
  unknownTypedNotice,
  UNREACHED_GROUP,
  UNREACHED_REASON,
} from "../copy/fallback";
import {
  DECLINE_REASONS,
  DRAFTING_FAILED,
  DRAFTING_LINE,
  emptyField,
  FILL_FORM,
  FILL_FORM_NAME,
  NOT_READY,
  nothingToTypeLine,
  PREFILL,
  PREFILL_NAME,
  PREFILLING,
  prefilledLine,
  prefillFailed,
  reviewNotice,
  SKIP_REASONS,
  TYPED_FIELDS,
} from "../copy/prefill";
import { ANSWERS_STALE_REFUSAL } from "../copy/brief";
import { type CopyPackage, isAnswersStale } from "./CopyPackageButton";
import { DriverOutcomeBanner } from "./DriverOutcomeBanner";
import { keptSentence, outcomeLine } from "./FormReadAction";
import { GHOST_BUTTON_CLASSES } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";
import { type RegenerateAnswers, RegenerateBanner } from "./RegenerateAnswers";
import { parisDate } from "./parisDate";

/** How far before a press a stored outcome may end and still be that press's (clock slack). */
const PRESS_SLACK_MS = 5000;

/** The server's count of fields left empty (the wire check keeps it equal to the lists). */
export function emptyCount(outcome: PrefillOutcome): number {
  return outcome.empty_count;
}

/** The one line of an outcome the driver did not stop: typed and empty counts, or nothing to type. */
export function prefillLine(outcome: PrefillOutcome): string | null {
  const status = outcome.status ?? null;
  if (status === null) return nothingToTypeLine(outcome.package_version, emptyCount(outcome));
  if (status === "ok") return prefilledLine(outcome.package_version, (outcome.filled ?? []).length, emptyCount(outcome));
  return null;
}

/** Whether the browser said nothing of what it typed: a `failed` fill with nothing reported. */
function typedUnknown(outcome: PrefillOutcome): boolean {
  return outcome.status === "failed" && (outcome.filled ?? []).length === 0;
}

/** Every field left empty, in groups, each with its reason in words; empty groups omitted. */
export function emptyGroups(outcome: PrefillOutcome): { heading: string; part: string; items: string[] }[] {
  const unknown = typedUnknown(outcome);
  return [
    {
      heading: unknown ? UNKNOWN_GROUP : UNREACHED_GROUP,
      part: unknown ? "prefill-unknown" : "prefill-unreached",
      items: (outcome.not_attempted ?? []).map((item) =>
        emptyField(item.label, unknown ? UNKNOWN_REASON : UNREACHED_REASON),
      ),
    },
    {
      heading: DECLINED_GROUP,
      part: "prefill-declined",
      items: (outcome.declined ?? []).map((item) => emptyField(item.label, DECLINE_REASONS[item.reason])),
    },
    {
      heading: SKIPPED_GROUP,
      part: "prefill-skipped",
      items: (outcome.skipped ?? []).map((item) => emptyField(item.label, SKIP_REASONS[item.reason])),
    },
  ].filter((group) => group.items.length > 0);
}

/** The notice over the empty fields, honest about what the fill did. */
export function noticeOf(outcome: PrefillOutcome): string {
  const count = emptyCount(outcome);
  if (outcome.status === "page_acted") return pageActedNotice(count);
  if (typedUnknown(outcome)) return unknownTypedNotice(count);
  if ((outcome.filled ?? []).length > 0) return partialNotice(count);
  return noneTypedNotice(count);
}

/** The newer of two outcomes, by when each ended; either may be absent. */
export function newerOutcome(first: PrefillOutcome | null, second: PrefillOutcome | null): PrefillOutcome | null {
  if (first === null) return second;
  if (second === null) return first;
  return Date.parse(second.at) > Date.parse(first.at) ? second : first;
}

/**
 * What a request the server refused or never answered says; a re-read list asks to press again;
 * stale answers ask for `Régénérer les réponses` (story 9.2).
 */
function failureMessage(err: unknown): string {
  if (err instanceof ApiRequestError && err.code === "form_changed") return FORM_CHANGED_AGAIN;
  if (isAnswersStale(err)) return ANSWERS_STALE_REFUSAL;
  return prefillFailed(reasonOf(err));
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

/** The empty-field notice: what to do, then every field left empty, uncollapsed. */
function EmptyNotice({ outcome }: { outcome: PrefillOutcome }) {
  if (emptyCount(outcome) === 0) return null;
  return (
    <div data-part="prefill-partial" className="mt-2">
      <p className="font-serif text-body-prose text-text-primary">{noticeOf(outcome)}</p>
      {emptyGroups(outcome).map((group) => (
        <FieldList key={group.part} heading={group.heading} part={group.part} items={group.items} />
      ))}
    </div>
  );
}

/**
 * A press whose read stopped it (story 9.5): an `ok` read that stored nothing is one line; any
 * other status is story 6.6's read banner, at this point of failure. Nothing was filled.
 */
function ReadStop({
  read,
  applyUrl,
  copy,
  onRetry,
}: {
  read: FormRead;
  applyUrl: string;
  copy: CopyPackage | null;
  onRetry: (() => void) | undefined;
}) {
  const banner = read.banner ?? null;
  if (read.status === "ok" || banner === null) {
    return (
      <p role="status" data-part="prefill-read-stop" className="mt-2 font-mono text-row-meta text-text-primary">
        {outcomeLine(read)}
      </p>
    );
  }
  return (
    <div data-part="prefill-read-stop" className="mt-2 max-w-[var(--spacing-measure)]">
      <DriverOutcomeBanner
        action="read"
        status={read.status}
        banner={banner}
        fresh
        remedyCode={read.remedy_code}
        wallMarkers={read.wall_markers}
        refusedAs={read.refused_as}
        note={keptSentence(read)}
        applyUrl={applyUrl}
        onRetry={onRetry}
        copy={copy}
      />
    </div>
  );
}

interface Acknowledgement {
  onAcknowledge: (() => void) | undefined;
  acknowledging: boolean;
}

/** What an outcome shows: the line or the banner, the fields typed before a stop, the empty ones. */
function OutcomeBlock({
  outcome,
  fresh,
  applyUrl,
  copy,
  onRetry,
  acknowledgement,
}: {
  outcome: PrefillOutcome;
  fresh: boolean;
  applyUrl: string;
  copy: CopyPackage | null;
  onRetry: (() => void) | undefined;
  acknowledgement: Acknowledgement;
}) {
  const status = outcome.status ?? null;
  const banner = outcome.banner;
  const typed = (outcome.filled ?? []).length;
  return (
    <div data-part="prefill-outcome" className="mt-2 max-w-[var(--spacing-measure)]">
      {status === null || status === "ok" || banner === null ? (
        <p role="status" className="font-mono text-row-meta text-text-primary">
          {prefillLine(outcome)}
        </p>
      ) : (
        <>
          <DriverOutcomeBanner
            action="prefill"
            status={status}
            banner={banner}
            remedyCode={outcome.remedy_code}
            wallMarkers={outcome.wall_markers}
            refusedAs={outcome.refused_as}
            pageActions={outcome.page_actions}
            typed={typedUnknown(outcome) ? null : typed}
            fresh={fresh}
            {...(fresh ? {} : { stamp: storedStamp(parisDate(outcome.at), outcome.package_version) })}
            applyUrl={applyUrl}
            onRetry={onRetry}
            copy={copy}
            onAcknowledge={status === "page_acted" ? acknowledgement.onAcknowledge : undefined}
            acknowledging={acknowledgement.acknowledging}
          />
          <FieldList
            heading={TYPED_FIELDS}
            part="prefill-typed"
            items={(outcome.filled ?? []).map((item) => item.label)}
          />
        </>
      )}
      <EmptyNotice outcome={outcome} />
    </div>
  );
}

/**
 * The Brief's one `Pré-remplir` (stories 6.5, 9.5), beside Copy Package. Pressing it sends the
 * pending answer edits, then asks the server, in one request, to read the form (a window opens
 * and closes) and, when every question has a current draft, to freeze the package and fill the
 * form from that snapshot in a new window, which is handed over: the app never submits. When the
 * read found questions with no current draft, nothing is filled: `onDrafting` hands the
 * answers-only job to the generation panel, which follows it; once it ended, the server's `step`
 * is `fill`, the button reads `Remplir le formulaire` (the fill against that read, on Bruno's next
 * click) and `review` names how many questions to read first. A read that did not end `ok` is
 * story 6.6's read banner, here. Disabled,
 * with the server's reason inline, when `readiness` is not `ready`; it stays focusable
 * (`aria-disabled`), so the reason is heard on keyboard focus. While the operation runs it is
 * busy. Then the newer of its own answer and `latest` (the Brief read) shows. An `ok` fill, or
 * one with nothing to type, is one line; any other status is story 6.6's banner, inside this
 * block (its retry only where the server allows it, never after the page acted). After the page
 * acted, the action stays disabled (`check_employer_site`) until Bruno presses `J'ai vérifié sur
 * le site de l'employeur` in the banner. Whenever a field stayed empty, a notice honest about
 * what the fill did lists every one, uncollapsed, with its reason. Nothing says the form was
 * sent. A failed or timed-out request reads the Brief again (the server may have stored an
 * outcome, which then replaces the error) and never says nothing was typed; its retry is
 * offered only while the action may run and the page did not act. Copy Package never depends
 * on any of this. Nothing here decides whether the form may be filled: the server does.
 */
export function PrefillAction({
  displayNo,
  readiness,
  latest,
  api,
  onDone,
  applyUrl = "",
  copy = null,
  onRegenerateAnswers,
  step = "read_then_fill",
  review = null,
  onDrafting,
  draftingFailed = false,
  job = null,
  onBusyChange,
}: {
  displayNo: number;
  readiness: PrefillReadiness;
  /** The Application's latest outcome, from the Brief read. */
  latest: PrefillOutcome | null;
  api: PrefillApi;
  /** Reads the Brief again once a pre-fill answered (its package version may be new). */
  onDone?: () => void;
  /** The employer page, offered as a plain link by a banner that allows it. */
  applyUrl?: string;
  /** The Brief's Copy Package, pressed by a banner's `Copier le paquet`. */
  copy?: CopyPackage | null;
  /** Starts the answers-only job (story 9.2), offered when the pre-fill was refused `answers_stale`. */
  onRegenerateAnswers?: RegenerateAnswers | undefined;
  /** Which button shows, as the server says (story 9.5): read then fill, or fill after the review. */
  step?: PrefillStep | null | undefined;
  /** The questions drafted after the latest read, to review before `Remplir le formulaire`. */
  review?: PrefillReview | null | undefined;
  /** Hands the answers-only job a press started to the panel that follows it. */
  onDrafting?: ((jobId: string) => void) | undefined;
  /** The press's own drafting ended without a draft for every question (the server says so). */
  draftingFailed?: boolean | undefined;
  /** The Offer's latest job, from the Brief read: a drafting job seen finished ends the line. */
  job?: { job_id: string; status: string } | null | undefined;
  /** Told when a press starts and ends, so `Relire le formulaire` waits meanwhile. */
  onBusyChange?: ((busy: boolean) => void) | undefined;
}) {
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<PrefillOutcome | null>(null);
  const [readStop, setReadStop] = useState<FormRead | null>(null);
  const [draftingJob, setDraftingJob] = useState<string | null>(null);
  const [stopped, setStopped] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [acknowledging, setAcknowledging] = useState(false);
  const [ackError, setAckError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const pressedAt = useRef<number | null>(null);
  const live = useRef(true);
  const reasonId = useId();
  const blocked = readiness !== "ready";
  const filling = step === "fill";
  // Whatever the order of events, the drafting line ends once the server names the review step,
  // says the drafting failed, or shows the followed job finished.
  const jobEnded = draftingJob !== null && job?.job_id === draftingJob && job.status === "finished";
  const drafting = draftingJob !== null && !filling && !draftingFailed && !jobEnded;
  const busyChange = useRef(onBusyChange);
  useEffect(() => {
    busyChange.current = onBusyChange;
  }, [onBusyChange]);
  useEffect(() => {
    busyChange.current?.(busy);
  }, [busy]);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  // A reloaded outcome that ended after the press explains a failed request: it replaces the
  // error; it also replaces a stopped read (story 9.5).
  useEffect(() => {
    const since = pressedAt.current;
    if (latest === null || since === null) return;
    if (Date.parse(latest.at) >= since - PRESS_SLACK_MS) {
      setError(null);
      setReadStop(null);
      setStopped(false);
    }
  }, [latest]);
  useEffect(() => {
    setReadStop(null);
  }, [step]);

  const press = (): void => {
    if (blocked || inFlight.current) return;
    inFlight.current = true;
    pressedAt.current = Date.now();
    setBusy(true);
    setError(null);
    setStale(false);
    setReadStop(null);
    setStopped(false);
    const asked: PrefillStep = filling ? "fill" : "read_then_fill";
    void (async () => {
      await flushAll();
      try {
        const pressed = await api.prefill(displayNo, asked);
        if (live.current) {
          const filled = pressed.prefill ?? null;
          setOutcome(filled); // a drafting or stopped press shows no earlier outcome
          setStopped(filled === null);
          setReadStop(pressed.result === "read_stopped" ? (pressed.read ?? null) : null);
          setDraftingJob(pressed.result === "drafting" ? (pressed.job_id ?? null) : null);
        }
        if (pressed.result === "drafting" && typeof pressed.job_id === "string") onDrafting?.(pressed.job_id);
        onDone?.();
      } catch (err) {
        if (live.current) {
          setError(failureMessage(err));
          setStale(isAnswersStale(err));
        }
        onDone?.(); // the server may have stored an outcome: reading the Brief again shows it
      } finally {
        inFlight.current = false;
        if (live.current) setBusy(false);
      }
    })();
  };

  const acknowledgeApi = api.acknowledge;
  const acknowledge = (): void => {
    if (acknowledgeApi === undefined || acknowledging) return;
    setAcknowledging(true);
    setAckError(null);
    acknowledgeApi(displayNo).then(
      () => {
        if (live.current) setAcknowledging(false);
        onDone?.();
      },
      (err: unknown) => {
        if (!live.current) return;
        setAcknowledging(false);
        setAckError(acknowledgeFailed(reasonOf(err)));
      },
    );
  };

  const newest = newerOutcome(outcome, latest);
  // After a drafting or stopped press, an outcome older than it is not this press's.
  const shown =
    stopped && newest !== null && pressedAt.current !== null &&
    Date.parse(newest.at) < pressedAt.current - PRESS_SLACK_MS
      ? null
      : newest;
  const since = pressedAt.current;
  const fresh =
    shown !== null && (shown === outcome || (since !== null && Date.parse(shown.at) >= since - PRESS_SLACK_MS));
  const pageActed = shown?.status === "page_acted";
  const reason = readiness === "ready" ? null : NOT_READY[readiness];
  const retryable = !blocked && !pageActed;
  const pending = readiness === "check_employer_site" && acknowledgeApi !== undefined;
  const label = filling ? FILL_FORM : PREFILL;
  const name = filling ? FILL_FORM_NAME : PREFILL_NAME;
  return (
    <div data-part="prefill" className="flex flex-col items-start">
      <button
        type="button"
        data-part="prefill-action"
        aria-disabled={blocked || busy}
        aria-busy={busy}
        aria-label={busy ? PREFILLING : name}
        aria-describedby={reason === null ? undefined : reasonId}
        onClick={press}
        className={`${GHOST_BUTTON_CLASSES} aria-disabled:cursor-default aria-disabled:text-text-annotation`}
      >
        {busy ? PREFILLING : label}
      </button>
      {reason === null ? null : (
        <p id={reasonId} data-part="prefill-reason" className="mt-1 font-mono text-row-meta text-text-annotation">
          {reason}
        </p>
      )}
      {filling && review !== null && review !== undefined ? (
        <p role="status" data-part="prefill-review" className="mt-1 font-serif text-body-prose text-text-primary">
          {reviewNotice(review.drafted.length)}
        </p>
      ) : null}
      {draftingFailed && !filling ? (
        <p role="status" data-part="prefill-drafting-failed" className="mt-1 font-serif text-body-prose text-text-primary">
          {DRAFTING_FAILED}
        </p>
      ) : null}
      {drafting ? (
        <p role="status" data-part="prefill-drafting" className="mt-1 font-mono text-row-meta text-text-primary">
          {DRAFTING_LINE}
        </p>
      ) : null}
      {readStop === null ? null : (
        <ReadStop read={readStop} applyUrl={applyUrl} copy={copy} onRetry={blocked ? undefined : press} />
      )}
      {shown === null ? null : (
        <OutcomeBlock
          outcome={shown}
          fresh={fresh}
          applyUrl={applyUrl}
          copy={copy}
          onRetry={blocked ? undefined : press}
          acknowledgement={{ onAcknowledge: pending ? acknowledge : undefined, acknowledging }}
        />
      )}
      {ackError === null ? null : (
        <div className="mt-2 max-w-[var(--spacing-measure)]">
          <InlineErrorBanner message={ackError} onRetry={acknowledge} retryLabel={RETRY_ACTION} />
        </div>
      )}
      {error === null ? null : (
        <div className="mt-2 max-w-[var(--spacing-measure)]">
          {stale && onRegenerateAnswers !== undefined ? (
            <RegenerateBanner
              message={error}
              regenerate={onRegenerateAnswers}
              onStarted={() => {
                setError(null);
                setStale(false);
              }}
            />
          ) : retryable ? (
            <InlineErrorBanner message={error} onRetry={press} retryLabel={RETRY_ACTION} />
          ) : (
            <InlineErrorBanner message={error} />
          )}
        </div>
      )}
    </div>
  );
}
