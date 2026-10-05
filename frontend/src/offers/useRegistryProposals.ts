/**
 * The registry proposals' state (story 8.6a): what the overnight probe proposed, the employers
 * declared in the app, those the file shadows, and Bruno's one-click decisions.
 *
 * - The proposals are read on mount, then again every `LIST_REFRESH_MS` while the page is
 *   visible. A failed read is silent and keeps the last answer: the notice is a convenience,
 *   never an alarm, and without the route (an older server) there is simply nothing to show.
 * - One decision at a time (`busy` names it). No read starts while a decision is in flight, and
 *   a read that started before or during one is dropped when it answers: a decision's answer is
 *   never overwritten by an older state.
 * - `declare` accepts from the morning list: it declares only. `declareAndRead` accepts from an
 *   Offer's Brief: it declares and confirms that Offer's match, after which `onConfirmed` reads
 *   the Offer again so its Brief replaces the paste form; when the server declared but could not
 *   read the posting, `notice` says so against that Offer. `dismiss` sets a proposed board aside
 *   for good; `dismissMatch` sets aside one Offer's matched posting, the board kept; `exclude`
 *   never searches the company again; `revoke` stops reading an accepted entry.
 * - Every decision answers the proposals as now shown, which replace the state at once; when the
 *   server committed it but could not read them (`null`), they are read again. A failure is
 *   `error`, until the next decision.
 * - `urls` (story 8.6b) reads the entry a pasted apply URL proposes and declares it ("Déclarer et
 *   lire"), under the same one-decision guard; the declaration's answer replaces the state like
 *   any decision's, and a failed one reads the state again (the server may have declared before
 *   failing). A retry answered "already declared" counts as declared. What the outcome says (not
 *   read, no sitemap, robots.txt unread) is `urlNotice`, kept until dismissed. `null` when the
 *   API has no such routes.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  type AppEntry,
  NO_PROPOSALS,
  type Proposal,
  type RegistryApi,
  type RegistryProposals,
  type UrlAccepted,
  type UrlProposal,
} from "../api/employers";
import { ApiRequestError, reasonOf } from "../api/http";
import {
  alreadyDeclared,
  DECISION_BUSY,
  decisionFailed,
  declaredDegraded,
  declaredNotRead,
  declaredSitemapsUnknown,
  declaredUrlNotRead,
} from "../copy/registry";

/** The refusal of a declaration whose employer is declared already. */
const EMPLOYER_ALREADY_DECLARED = "employer_already_declared";
import { LIST_REFRESH_MS } from "./useMorningList";

export interface RegistryProposalsState {
  proposals: readonly Proposal[];
  accepted: readonly AppEntry[];
  shadowed: readonly AppEntry[];
  /** The proposal or entry whose decision is in flight; `null` otherwise. */
  busy: string | null;
  /** Why the last decision failed; `null` otherwise. */
  error: string | null;
  /** A declaration that could not read its Offer's posting, against that Offer; or `null`. */
  notice: { displayNo: number; text: string } | null;
  declare: (id: string) => void;
  declareAndRead: (id: string, displayNo: number) => void;
  dismiss: (id: string) => void;
  dismissMatch: (id: string, displayNo: number) => void;
  exclude: (id: string) => void;
  revoke: (id: string) => void;
  /** A pasted apply URL's proposal and its declaration (story 8.6b); `null` without the routes. */
  urls: UrlProposals | null;
  /**
   * What the last URL declaration says against its Offer (not read, no sitemap, robots.txt
   * unread, already declared): it stays, in the Brief or the detail, until dismissed.
   */
  urlNotice: { displayNo: number; text: string } | null;
  dismissUrlNotice: () => void;
}

/** A pasted apply URL's proposal, read and declared for one Offer (story 8.6b). */
export interface UrlProposals {
  preview: (displayNo: number, url: string) => Promise<UrlProposal>;
  /**
   * Declare it and read the posting; resolves `true` once it is declared (a retry answered
   * "already declared" included), and rejects when nothing was declared, or while another
   * decision is in flight.
   */
  accept: (displayNo: number, url: string, employer: string) => Promise<boolean>;
}

function ignore(): void {
  // No Offer to read again.
}

export function useRegistryProposals(
  api: RegistryApi | undefined,
  onConfirmed: () => void = ignore,
): RegistryProposalsState {
  const [state, setState] = useState<RegistryProposals>(NO_PROPOSALS);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ displayNo: number; text: string } | null>(null);
  /** Moves when a read starts, and when a decision starts or ends: a stale answer is dropped. */
  const epoch = useRef(0);
  const deciding = useRef(false);

  const read = useCallback(() => {
    if (api === undefined || deciding.current) return;
    const mine = ++epoch.current;
    api.read().then(
      (fresh) => {
        if (mine === epoch.current && !deciding.current) setState(fresh);
      },
      () => {
        // Silent: the last answer stays.
      },
    );
  }, [api]);

  useEffect(() => {
    read();
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") read();
    }, LIST_REFRESH_MS);
    return () => clearInterval(timer);
  }, [read]);

  const decide = useCallback(
    (id: string, call: () => Promise<RegistryProposals | null>, after: () => void = ignore) => {
      if (api === undefined || deciding.current) return;
      deciding.current = true;
      epoch.current += 1; // a read in flight must not undo the decision's answer
      setBusy(id);
      setError(null);
      setNotice(null);
      let reread = false;
      call()
        .then(
          (fresh) => {
            epoch.current += 1;
            if (fresh === null) reread = true;
            else setState(fresh);
            after();
          },
          (err: unknown) => setError(decisionFailed(reasonOf(err))),
        )
        .finally(() => {
          deciding.current = false;
          setBusy(null);
          if (reread) read();
        });
    },
    [api, read],
  );

  const declare = useCallback(
    (id: string) => {
      if (api === undefined) return;
      decide(id, async () => (await api.accept(id, null)).state);
    },
    [api, decide],
  );

  const declareAndRead = useCallback(
    (id: string, displayNo: number) => {
      if (api === undefined) return;
      const employer = state.proposals.find((p) => p.id === id)?.employer ?? "";
      let confirmed = false;
      decide(
        id,
        async () => {
          const outcome = await api.accept(id, displayNo);
          confirmed = outcome.confirmed;
          return outcome.state;
        },
        () => {
          if (confirmed) onConfirmed();
          else setNotice({ displayNo, text: declaredNotRead(employer) });
        },
      );
    },
    [api, decide, onConfirmed, state.proposals],
  );

  const dismiss = useCallback(
    (id: string) => {
      if (api !== undefined) decide(id, () => api.reject(id));
    },
    [api, decide],
  );

  const dismissMatch = useCallback(
    (id: string, displayNo: number) => {
      if (api !== undefined) decide(id, () => api.rejectMatch(id, displayNo));
    },
    [api, decide],
  );

  const exclude = useCallback(
    (id: string) => {
      if (api !== undefined) decide(id, () => api.exclude(id));
    },
    [api, decide],
  );

  const revoke = useCallback(
    (id: string) => {
      if (api !== undefined) decide(id, () => api.revoke(id));
    },
    [api, decide],
  );

  const preview = api?.previewUrl;
  const acceptUrl = api?.acceptUrl;
  const [urlNotice, setUrlNotice] = useState<{ displayNo: number; text: string } | null>(null);
  const dismissUrlNotice = useCallback(() => setUrlNotice(null), []);
  const declareUrl = useCallback(
    async (displayNo: number, url: string, employer: string): Promise<boolean> => {
      if (acceptUrl === undefined) throw new Error(DECISION_BUSY);
      if (deciding.current) throw new Error(DECISION_BUSY);
      deciding.current = true;
      epoch.current += 1; // a read in flight must not undo the declaration's answer
      setUrlNotice(null);
      let reread = false;
      try {
        const outcome = await acceptUrl(displayNo, url);
        epoch.current += 1;
        if (outcome.state === null) reread = true;
        else setState(outcome.state);
        const text = urlOutcomeNotice(employer, outcome);
        if (text !== null) setUrlNotice({ displayNo, text });
        return true;
      } catch (err: unknown) {
        reread = true; // the server may have declared it before failing: read what it holds
        if (err instanceof ApiRequestError && err.code === EMPLOYER_ALREADY_DECLARED) {
          setUrlNotice({ displayNo, text: alreadyDeclared(employer) });
          return true; // a retry of a declaration that went through: it is declared
        }
        throw err;
      } finally {
        deciding.current = false;
        if (reread) read();
      }
    },
    [acceptUrl, read],
  );
  const urls = useMemo<UrlProposals | null>(
    () =>
      preview === undefined || acceptUrl === undefined ? null : { preview, accept: declareUrl },
    [preview, acceptUrl, declareUrl],
  );

  return {
    proposals: state.proposals,
    accepted: state.accepted,
    shadowed: state.shadowed,
    busy,
    error,
    notice,
    declare,
    declareAndRead,
    dismiss,
    dismissMatch,
    exclude,
    revoke,
    urls,
    urlNotice,
    dismissUrlNotice,
  };
}

/** What a URL declaration's outcome says against its Offer, or `null` when all went well. */
export function urlOutcomeNotice(employer: string, outcome: UrlAccepted): string | null {
  if (!outcome.confirmed) return declaredUrlNotRead(employer);
  if (outcome.degraded) return declaredDegraded(employer, outcome.cause);
  if (outcome.sitemaps_unknown) return declaredSitemapsUnknown(employer);
  return null;
}
