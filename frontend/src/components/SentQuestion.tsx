import { useCallback, useEffect, useId, useRef, useState } from "react";

import type { ApplicationApi, BriefSubmitted } from "../api/application";
import { reasonOf } from "../api/http";
import {
  SENT_POLL_LIMIT,
  SENT_POLL_MS,
  type SentQuestion,
  type SentQuestionApi,
} from "../api/sentQuestion";
import { applicationNotMarked } from "../copy/brief";
import { acknowledgeFailed } from "../copy/fallback";
import {
  SENT_GROUP,
  SENT_LAST_TIME,
  SENT_NOT_YET,
  SENT_QUESTION,
  SENT_QUESTION_PAGE_ACTED,
  SENT_STALE,
  SENT_UNDERSTOOD,
  SENT_YES,
  sentNotRecorded,
  SITE_CHECK_NOT_RECORDED,
} from "../copy/sent";
import { GhostButton } from "./GhostButton";
import { InlineErrorBanner } from "./InlineErrorBanner";

/**
 * What one opening of the Brief remembers about the question (story 9.6), whatever remounts below
 * it: the fills shown (recorded once per opening), focused or answered, and the re-reads spent.
 */
export interface SentOpening {
  shown: Set<string>;
  focused: Set<string>;
  done: Set<string>;
  polls: number;
}

/** One `SentOpening` per mount of the Brief, which `App` keys by the Offer's number: one opening. */
export function useSentOpening(): SentOpening {
  const opening = useRef<SentOpening>({ shown: new Set(), focused: new Set(), done: new Set(), polls: 0 });
  return opening.current;
}

export interface SentQuestionProps {
  displayNo: number;
  /** The question the Brief read carries (`sent_question`); `null` without one. */
  initial: SentQuestion | null;
  api: SentQuestionApi;
  /** The existing mark route (story 3.11): `Oui` is Bruno's explicit mark. */
  applicationApi: ApplicationApi;
  /** The 6.6 acknowledgement, which must succeed first when the fill ended `page_acted`. */
  acknowledge?: ((ref: number) => Promise<boolean>) | undefined;
  /** The Application is marked submitted already: nothing is asked. */
  submitted: boolean;
  /** `Oui` marked it: the footer shows the submitted line. */
  onMarked: (marked: BriefSubmitted) => void;
  /** This opening's memory, from `useSentOpening` in the Brief. */
  opening: SentOpening;
}

function asks(question: SentQuestion | null): question is SentQuestion {
  return question !== null && question.window === "closed";
}

function waits(question: SentQuestion | null): boolean {
  return question !== null && question.window !== "closed";
}

/** Whether the page is visible: the re-reads pause while it is hidden. */
function usePageVisible(): boolean {
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  useEffect(() => {
    const onChange = (): void => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);
  return visible;
}

/**
 * The question's state. While the fill's window is open or unknown it reads the question again
 * every `SENT_POLL_MS`, while the page is visible, at most `SENT_POLL_LIMIT` times per opening; a
 * reply is dropped when a newer read changed the question meanwhile or named another fill. Once
 * closed, the question is shown and recorded as shown once per opening (never a presumed one),
 * and kept until it is answered or the Brief closes. Nothing here marks anything but `yes`, which
 * only Bruno's press calls.
 */
function useSentQuestion(props: SentQuestionProps) {
  const { displayNo, initial, api, applicationApi, acknowledge, onMarked, opening } = props;
  const [question, setQuestion] = useState<SentQuestion | null>(
    initial !== null && opening.done.has(initial.fill_ref) ? null : initial,
  );
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [polled, setPolled] = useState(0);
  const live = useRef(true);
  const serial = useRef(0);
  const current = useRef(question);
  current.current = question;
  const visible = usePageVisible();

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  // A later Brief read names a new fill, or none; a question shown in this opening stays.
  useEffect(() => {
    setQuestion((kept) => {
      if (initial !== null && opening.done.has(initial.fill_ref)) return kept;
      if (initial === null && kept !== null && opening.shown.has(kept.fill_ref)) return kept;
      if (initial?.fill_ref === kept?.fill_ref && initial?.window === kept?.window) return kept;
      serial.current += 1; // a newer read: a reply already in flight is dropped
      return initial;
    });
  }, [initial, opening]);

  const waiting = waits(question) && visible && opening.polls < SENT_POLL_LIMIT;
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = window.setTimeout(() => {
      opening.polls += 1;
      const sent = serial.current;
      const asked = current.current?.fill_ref ?? null;
      const settle = (next: SentQuestion | null | undefined): void => {
        if (!live.current) return;
        const fresh = serial.current === sent && (current.current?.fill_ref ?? null) === asked;
        if (fresh && next !== undefined && (next === null || next.fill_ref === asked)) {
          serial.current += 1;
          setQuestion(next);
        }
        setPolled((count) => count + 1);
      };
      // An unread question waits for the next read; the opening's budget bounds the waiting.
      api.read(displayNo).then((state) => settle(state.question ?? null), () => settle(undefined));
    }, SENT_POLL_MS);
    return () => window.clearTimeout(timer);
  }, [waiting, polled, api, displayNo, opening]);

  const shownRef = asks(question) && question.presumed !== true ? question.fill_ref : null;
  useEffect(() => {
    if (shownRef === null || opening.shown.has(shownRef)) return;
    opening.shown.add(shownRef);
    // A showing that is not recorded only lets the question come back once more: no banner.
    api.record(displayNo, shownRef, "shown").catch(() => undefined);
  }, [shownRef, api, displayNo, opening]);

  const fail = (message: string): void => {
    if (!live.current) return;
    setBusy(false);
    setError(message);
  };
  const answered = (fillRef: string): void => {
    opening.done.add(fillRef);
    if (!live.current) return;
    setBusy(false);
    setError(null);
    setQuestion(null);
  };

  const yes = useCallback(async (): Promise<void> => {
    if (!asks(question) || busy || question.stale === true) return;
    setBusy(true);
    setError(null);
    if (question.page_acted === true && question.site_checked !== true) {
      // After page_acted, nothing is marked unless the site check is recorded first.
      let checked = false;
      try {
        checked = acknowledge !== undefined && (await acknowledge(displayNo));
      } catch (err: unknown) {
        fail(acknowledgeFailed(reasonOf(err)));
        return;
      }
      if (!checked) {
        fail(SITE_CHECK_NOT_RECORDED);
        return;
      }
    }
    try {
      const marked = await applicationApi.markSubmitted(displayNo, question.package_version);
      answered(question.fill_ref);
      onMarked({ package_version: marked.package_version, at: marked.at });
    } catch (err: unknown) {
      fail(applicationNotMarked(reasonOf(err)));
    }
  }, [question, busy, acknowledge, applicationApi, displayNo, onMarked]);

  const notYet = useCallback(async (): Promise<void> => {
    if (!asks(question) || busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.record(displayNo, question.fill_ref, "not_yet");
      answered(question.fill_ref);
    } catch (err: unknown) {
      fail(sentNotRecorded(reasonOf(err)));
    }
  }, [question, busy, api, displayNo]);

  return { question: asks(question) ? question : null, busy, error, yes, notYet };
}

function wording(question: SentQuestion): string {
  if (question.stale === true) return SENT_STALE;
  return question.page_acted === true ? SENT_QUESTION_PAGE_ACTED : SENT_QUESTION;
}

/**
 * `Tu l'as envoyée ? [Oui] [Pas encore]` (story 9.6), in the Brief footer's action area, once the
 * window a fill handed over is closed. A question there when the Brief opens takes focus; one that
 * appears later (the window closed while the Brief was open) is announced politely and leaves the
 * focus where Bruno is typing. Both answers are buttons, reachable by keyboard. `Oui` calls the
 * mark route with the version that fill typed (after `page_acted`, only once the site check is
 * recorded); `Pas encore` dismisses it for that fill. When a newer version was frozen since, it
 * points to `Mark as submitted` and offers only `Compris`. Its return says it is the last time.
 */
export function SentQuestionPrompt(props: SentQuestionProps) {
  const { question, busy, error, yes, notYet } = useSentQuestion(props);
  const { opening, initial } = props;
  const textId = useId();
  const box = useRef<HTMLDivElement>(null);
  // The question there when this prompt first rendered: the Brief's opening, not a timed read.
  const atLoad = useRef(asks(initial) ? initial.fill_ref : null);
  const visible = question !== null && !props.submitted;
  const ref = question?.fill_ref ?? null;
  const loaded = visible && ref === atLoad.current;

  useEffect(() => {
    if (!loaded || ref === null || opening.focused.has(ref)) return;
    opening.focused.add(ref);
    box.current?.focus();
  }, [loaded, ref, opening]);

  return (
    // Focused at load: not also announced. Appearing later: announced, focus left alone.
    <div data-part="sent-question-live" aria-live={loaded ? "off" : "polite"}>
      {!visible ? null : (
        <div
          ref={box}
          tabIndex={-1}
          role="group"
          aria-label={SENT_GROUP}
          aria-describedby={textId}
          aria-busy={busy ? true : undefined}
          data-part="sent-question"
          className="mt-3 max-w-[var(--spacing-measure)]"
        >
          <p id={textId} className="font-serif text-body-prose text-text-primary">
            {wording(question)}
            {question.again === true ? <span data-part="sent-question-last"> {SENT_LAST_TIME}</span> : null}
          </p>
          <div className="mt-2 flex flex-wrap items-baseline gap-3">
            {question.stale === true ? (
              <GhostButton label={SENT_UNDERSTOOD} onClick={() => void notYet()} disabled={busy} />
            ) : (
              <>
                <GhostButton label={SENT_YES} onClick={() => void yes()} disabled={busy} />
                <GhostButton label={SENT_NOT_YET} onClick={() => void notYet()} disabled={busy} />
              </>
            )}
          </div>
          {error === null ? null : (
            <div className="mt-3">
              <InlineErrorBanner message={error} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
