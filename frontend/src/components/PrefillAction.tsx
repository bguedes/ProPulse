import { useEffect, useId, useRef, useState } from "react";

import { flushAll } from "../answers/flush";
import { ApiRequestError, reasonOf } from "../api/http";
import type { PrefillApi, PrefillOutcome, PrefillReadiness } from "../api/prefill";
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
  emptyField,
  NOT_READY,
  nothingToTypeLine,
  PREFILL,
  PREFILL_NAME,
  PREFILLING,
  prefilledLine,
  prefillFailed,
  SKIP_REASONS,
  TYPED_FIELDS,
} from "../copy/prefill";
import { ANSWERS_STALE_REFUSAL } from "../copy/brief";
import { type CopyPackage, isAnswersStale } from "./CopyPackageButton";
import { DriverOutcomeBanner } from "./DriverOutcomeBanner";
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
 * The Brief's `Pré-remplir le formulaire` (story 6.5), beside Copy Package. Pressing it sends the
 * pending answer edits, then asks the server to freeze the package and fill the form from that
 * snapshot in a visible browser window, which is handed over: the app never submits. Disabled,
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
}) {
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<PrefillOutcome | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [acknowledging, setAcknowledging] = useState(false);
  const [ackError, setAckError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const pressedAt = useRef<number | null>(null);
  const live = useRef(true);
  const reasonId = useId();
  const blocked = readiness !== "ready";

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  // A reloaded outcome that ended after the press explains a failed request: it replaces the error.
  useEffect(() => {
    const since = pressedAt.current;
    if (latest === null || since === null) return;
    if (Date.parse(latest.at) >= since - PRESS_SLACK_MS) setError(null);
  }, [latest]);

  const press = (): void => {
    if (blocked || inFlight.current) return;
    inFlight.current = true;
    pressedAt.current = Date.now();
    setBusy(true);
    setError(null);
    setStale(false);
    void (async () => {
      await flushAll();
      try {
        const answered = await api.prefill(displayNo);
        if (live.current) setOutcome(answered);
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

  const shown = newerOutcome(outcome, latest);
  const since = pressedAt.current;
  const fresh =
    shown !== null && (shown === outcome || (since !== null && Date.parse(shown.at) >= since - PRESS_SLACK_MS));
  const pageActed = shown?.status === "page_acted";
  const reason = readiness === "ready" ? null : NOT_READY[readiness];
  const retryable = !blocked && !pageActed;
  const pending = readiness === "check_employer_site" && acknowledgeApi !== undefined;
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
