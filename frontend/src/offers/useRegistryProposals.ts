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
 */
import { useCallback, useEffect, useRef, useState } from "react";

import {
  type AppEntry,
  NO_PROPOSALS,
  type Proposal,
  type RegistryApi,
  type RegistryProposals,
} from "../api/employers";
import { reasonOf } from "../api/http";
import { decisionFailed, declaredNotRead } from "../copy/registry";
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
  };
}
