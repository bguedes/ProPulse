/**
 * The morning list's state: the default queue, the selected Offer, the dream flag and the
 * manual Watcher run.
 *
 * - The queue is read once on mount, and again after each manual run.
 * - Selecting an Offer clears the pane and reads its detail (`GET /api/offers/{ref}`), and
 *   nothing else: it never scores, adapts, packages or opens a browser. A late answer for an
 *   earlier pick is dropped.
 * - The dream flag flips on screen at once, then is stored. Each Offer's saves are numbered:
 *   only the latest one's answer is applied, and a failure reverts the flag only when it is
 *   still the latest, so a late failure never undoes a later success.
 * - A manual run keeps the rail in skeleton rows until the queue is read again; the selected
 *   Offer is then read again, or the selection cleared when it left the queue. A refusal (a
 *   run already in progress) or any error is an inline masthead line, never a toast; a polite
 *   status line says the run started and how it ended.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { type Fetcher, reasonOf } from "../api/http";
import {
  listOffers,
  type OfferDetail,
  type OfferSummary,
  readOffer,
  setDream,
} from "../api/offers";
import { readWatcher, runWatcher, type WatcherRun, type WatcherState } from "../api/watcher";
import {
  dreamNotSaved,
  offerNotLoaded,
  offersNotLoaded,
  WATCHER_FINISHED,
  WATCHER_RUNNING,
  watcherEnded,
  watcherNotRun,
  watcherRemedy,
} from "../copy/offers";

export interface MorningApi {
  list: () => Promise<OfferSummary[]>;
  get: (ref: number) => Promise<OfferDetail>;
  setDream: (ref: number, isDream: boolean) => Promise<OfferDetail>;
  run: () => Promise<WatcherRun>;
  watcher: () => Promise<WatcherState>;
}

/** The API over `fetcher`: the only requests the morning list ever sends. */
export function morningApi(fetcher: Fetcher): MorningApi {
  return {
    list: () => listOffers(fetcher),
    get: (ref) => readOffer(ref, fetcher),
    setDream: (ref, isDream) => setDream(ref, isDream, fetcher),
    run: () => runWatcher(fetcher),
    watcher: () => readWatcher(fetcher),
  };
}

export const SERVER_MORNING: MorningApi = morningApi((input, init) => fetch(input, init));

/** The last run's finish, as the server gave it: `null` before any run, `undefined` unknown. */
export type LastRun = string | null | undefined;

export interface MorningState {
  offers: OfferSummary[] | null;
  listError: string | null;
  selected: number | null;
  detail: OfferDetail | null;
  detailError: string | null;
  dreamError: string | null;
  running: boolean;
  watcherError: string | null;
  /** The polite status line of a manual run; empty before any. */
  watcherStatus: string;
  lastRun: LastRun;
  select: (ref: number) => void;
  toggleDream: () => void;
  runNow: () => void;
}

function withDream<T extends OfferSummary>(offer: T, ref: number, isDream: boolean): T {
  return offer.display_no === ref ? { ...offer, is_dream: isDream } : offer;
}

export function useMorningList(api: MorningApi = SERVER_MORNING): MorningState {
  const [offers, setOffers] = useState<OfferSummary[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [detail, setDetail] = useState<OfferDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [dreamError, setDreamError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [watcherError, setWatcherError] = useState<string | null>(null);
  const [watcherStatus, setWatcherStatus] = useState("");
  const [lastRun, setLastRun] = useState<LastRun>(undefined);
  const live = useRef(true);
  const picked = useRef<number | null>(null);
  const dreamSaves = useRef(new Map<number, number>());

  /** Read the queue; resolves with it, or `null` when it could not be read. */
  const loadList = useCallback(
    (): Promise<OfferSummary[] | null> =>
      Promise.resolve()
        .then(() => api.list())
        .then(
          (loaded) => {
            if (!live.current) return null;
            setOffers(loaded);
            setListError(null);
            return loaded;
          },
          (err: unknown) => {
            if (!live.current) return null;
            setOffers((current) => current ?? []);
            setListError(offersNotLoaded(reasonOf(err)));
            return null;
          },
        ),
    [api],
  );

  const loadWatcher = useCallback(
    (): Promise<void> =>
      Promise.resolve()
        .then(() => api.watcher())
        .then(
          (state) => {
            if (live.current) setLastRun(state.last_run?.finished_at ?? null);
          },
          () => {
            // The last run stays unknown; the empty state then omits its line.
          },
        ),
    [api],
  );

  useEffect(() => {
    live.current = true;
    void loadList();
    void loadWatcher();
    return () => {
      live.current = false;
    };
  }, [loadList, loadWatcher]);

  const select = useCallback(
    (ref: number) => {
      picked.current = ref;
      setSelected(ref);
      setDetail(null);
      setDreamError(null);
      setDetailError(null);
      Promise.resolve()
        .then(() => api.get(ref))
        .then(
          (loaded) => {
            if (live.current && picked.current === ref) setDetail(loaded);
          },
          (err: unknown) => {
            if (!live.current || picked.current !== ref) return;
            setDetail(null);
            setDetailError(offerNotLoaded(reasonOf(err)));
          },
        );
    },
    [api],
  );

  const applyDream = useCallback((ref: number, isDream: boolean) => {
    setOffers((current) => current?.map((offer) => withDream(offer, ref, isDream)) ?? null);
    setDetail((current) => (current === null ? null : withDream(current, ref, isDream)));
  }, []);

  const toggleDream = useCallback(() => {
    if (selected === null) return;
    const row =
      offers?.find((offer) => offer.display_no === selected) ??
      (detail?.display_no === selected ? detail : undefined);
    if (row === undefined) return;
    const ref = selected;
    const next = !row.is_dream;
    const save = (dreamSaves.current.get(ref) ?? 0) + 1;
    dreamSaves.current.set(ref, save);
    const latest = (): boolean => live.current && dreamSaves.current.get(ref) === save;
    applyDream(ref, next);
    setDreamError(null);
    Promise.resolve()
      .then(() => api.setDream(ref, next))
      .then(
        (stored) => {
          if (latest()) applyDream(ref, stored.is_dream);
        },
        (err: unknown) => {
          if (!latest()) return;
          applyDream(ref, !next);
          setDreamError(dreamNotSaved(reasonOf(err)));
        },
      );
  }, [api, applyDream, detail, offers, selected]);

  /** After the queue is read again: read the pick again, or clear it if it left the queue. */
  const refreshPick = useCallback(
    (loaded: OfferSummary[] | null) => {
      const ref = picked.current;
      if (loaded === null || ref === null || !live.current) return;
      if (loaded.some((offer) => offer.display_no === ref)) {
        select(ref);
        return;
      }
      picked.current = null;
      setSelected(null);
      setDetail(null);
      setDetailError(null);
      setDreamError(null);
    },
    [select],
  );

  const runNow = useCallback(() => {
    if (running) return;
    setRunning(true);
    setWatcherError(null);
    setWatcherStatus(WATCHER_RUNNING);
    Promise.resolve()
      .then(() => api.run())
      .then(
        async (run) => {
          const problem =
            run.status === "ok"
              ? null
              : run.remedy === null
                ? watcherEnded(run.status)
                : watcherRemedy(run.remedy);
          if (live.current) {
            setWatcherError(problem);
            setWatcherStatus(problem ?? WATCHER_FINISHED);
          }
          const [loaded] = await Promise.all([loadList(), loadWatcher()]);
          refreshPick(loaded);
        },
        (err: unknown) => {
          if (!live.current) return;
          const problem = watcherNotRun(reasonOf(err));
          setWatcherError(problem);
          setWatcherStatus(problem);
        },
      )
      .finally(() => {
        if (live.current) setRunning(false);
      });
  }, [api, loadList, loadWatcher, refreshPick, running]);

  return {
    offers,
    listError,
    selected,
    detail,
    detailError,
    dreamError,
    running,
    watcherError,
    watcherStatus,
    lastRun,
    select,
    toggleDream,
    runNow,
  };
}
