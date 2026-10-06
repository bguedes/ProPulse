/**
 * The morning list's state: the default queue, the selected Offer, the dream flag and the
 * manual Watcher run.
 *
 * - The queue is read on mount and after each manual run. It is also read again in the
 *   background, with the Watcher state, once the last read of the queue is `LIST_REFRESH_MS`
 *   old (never sooner), while the document is visible, no manual run is in progress and no
 *   other read of the queue is in flight; a return to the page (focus or visibility) checks at
 *   once. Scores that settle and Offers from scheduled runs then appear on their own. For the
 *   queue, the Watcher state and the detail alike, only the latest read's answer is applied.
 * - A background read is silent: no toast, no status line, no skeleton, and a failure keeps
 *   the last list with no banner. It keeps the selection: the pane is read again quietly (never
 *   cleared) when the selected row differs from what the pane shows, or the pane is empty, and
 *   stays open when the Offer left the queue. A quiet success clears a detail error.
 * - A dream flag whose save is in flight, or settled after a read was sent, keeps its on-screen
 *   value over that read's answer.
 * - Selecting an Offer clears the pane and reads its detail (`GET /api/offers/{ref}`), and
 *   nothing else: it never scores, adapts, packages or opens a browser. A late answer for an
 *   earlier pick is dropped.
 * - The dream flag flips on screen at once, then is stored. Each Offer's saves are numbered:
 *   only the latest one's answer is applied, and a failure reverts the flag only when it is
 *   still the latest, so a late failure never undoes a later success.
 * - A manual run keeps the rail in skeleton rows until the queue is read again; the selected
 *   Offer is then read again, or the selection cleared when it left the queue. A refusal (a
 *   run already in progress) or any error is an error banner at the top of the main pane,
 *   never a toast; a polite status line says the run started and how it ended.
 * - Each error has its natural retry: `reload` reads the queue again, `reloadDetail` the
 *   selected Offer, `toggleDream` re-toggles (the flag reverted), and `runNow` runs again.
 *   `refreshDetail` reads the selected Offer again without clearing the pane (a generation
 *   ended, a Judge override recorded), so the answers grid keeps its unsaved edits; asked while
 *   a detail or Brief read is in flight, it is queued and runs once (however often it was asked)
 *   when that read settles, for the Offer still picked; a failure is `refreshError`, shown in the
 *   pane with a retry.
 * - `hydrate` stores the text pasted for the selected Offer (story 3.2), one store per Offer at
 *   a time: `hydrating` holds for that Offer only, from the post until its detail is read again
 *   (so no second post can leave meanwhile), and another Offer picked meanwhile stays usable.
 *   On success the polite status line says the text is stored and queued for scoring, the queue
 *   is read quietly, and `hydratedTick` moves so the pane can take focus back. A failure is kept
 *   against its Offer, shown in its paste form whenever it is selected, until its next store.
 *   Nothing is generated: the server only stores the text and re-queues the Offer for scoring.
 *   A URL pasted alone on a host the server refuses as `apply_url_undeclared` (story 8.6b) is no
 *   failure: it is kept against its Offer as `undeclaredUrl`, and the pane proposes declaring
 *   its employer in place of the refusal, until `clearUndeclared` or the Offer's next store.
 *   Without the URL proposal routes, it is shown like any refusal, with the server's reason.
 * - A hydrated Offer's pane is its Application Brief (story 3.9B): once its detail is read, its
 *   Brief is read too (`GET /api/offers/{ref}/brief`), with the same rules (only the latest read
 *   for the Offer still picked is applied); a snippet-only Offer has none. Every detail read
 *   reads the Brief again, so selection, `refreshDetail` (a generation ended) and a quiet
 *   background read all refresh it. A failed read is `briefError`, whose retry is `reloadBrief`;
 *   a quiet one keeps the Brief shown and is `refreshError` (or updates `briefError` when no
 *   Brief is shown, so two banners never stack). A quiet read clears `refreshError` only once
 *   its Brief read settled, and `refreshDetail` also waits for a Brief read in flight.
 * - Selecting the Offer already picked (a retry, a run that kept it) reads it again without
 *   clearing the pane, so the Brief stays mounted.
 * - A `fetched` Offer (story 8.4b) keeps the detail, like a snippet-only one, and has no Brief.
 *   `confirmMatch` and `rejectMatch` answer its found posting, naming the read shown, one answer
 *   per Offer at a time (`matching`), following `hydrate`'s pattern: the post, a quiet read of
 *   the queue, the detail read again. A confirmation announces itself and moves `hydratedTick`
 *   (the strip is gone, the heading takes focus); a rejection that left no found posting moves it
 *   too and keeps the host, so the paste form says no other posting matched there. A failure is
 *   kept against its Offer (`matchError`) until its next answer, and the detail is read again
 *   quietly, since a refusal means the pane is stale.
 * - `careersDegraded` lists the employers' careers sources the Watcher state reports as changed
 *   (story 8.5), from every read of the Watcher state; a failed read keeps the last list.
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { type BriefView, readBrief } from "../api/brief";
import { type RegistryApi, registryApi } from "../api/employers";
import { ApiRequestError, type Fetcher, reasonOf } from "../api/http";
import {
  type AutoPause,
  confirmMatch,
  hydrateOffer,
  isHydrated,
  listOffersPage,
  type OfferDetail,
  type OfferPage,
  type OfferSummary,
  readOffer,
  rejectMatch,
  setDream,
} from "../api/offers";
import { briefNotLoaded } from "../copy/brief";

import {
  type CareersDegraded,
  readWatcher,
  runWatcher,
  type WatcherRun,
  type WatcherState,
} from "../api/watcher";
import {
  dreamNotSaved,
  HYDRATE_STORED,
  hydrateNotSaved,
  MATCH_CONFIRMED,
  autoMatchNotRejected,
  matchNotConfirmed,
  matchNotRejected,
  offerNotLoaded,
  offerNotRefreshed,
  offersNotLoaded,
  WATCHER_FINISHED,
  WATCHER_RUNNING,
  watcherEnded,
  watcherNotRun,
  watcherRemedy,
} from "../copy/offers";

/** The refusal of a pasted URL whose host is undeclared and could be (story 8.6b). */
export const APPLY_URL_UNDECLARED = "apply_url_undeclared";

export interface MorningApi {
  list: () => Promise<OfferSummary[]>;
  /**
   * How many Offers the last `list` answer counted as hidden digest lines (quick fix QF-1,
   * `meta.chrome_hidden`); a test that leaves it out shows none.
   */
  chromeHidden?: () => number;
  /** Why overnight generation is paused, from the last `list` answer (story 9.4). */
  autoPause?: () => AutoPause | null;
  get: (ref: number) => Promise<OfferDetail>;
  setDream: (ref: number, isDream: boolean) => Promise<OfferDetail>;
  hydrate: (ref: number, text: string, applyUrl: string) => Promise<OfferDetail>;
  /** Confirm the found posting `readId` of Offer `ref` (story 8.4b); the Offer as stored. */
  confirmMatch: (ref: number, readId: string) => Promise<OfferDetail>;
  /** Set it aside; the Offer as now shown, with the next found posting or none. */
  rejectMatch: (ref: number, readId: string, automatic?: boolean) => Promise<OfferDetail>;
  /** The Application Brief of a hydrated Offer (story 3.9B). */
  brief: (ref: number) => Promise<BriefView>;
  run: () => Promise<WatcherRun>;
  watcher: () => Promise<WatcherState>;
  /** The registry proposals (story 8.6a); a test that leaves it out sends none of them. */
  registry?: RegistryApi;
}

/** The API over `fetcher`: the only requests the morning list ever sends. */
export function morningApi(fetcher: Fetcher): MorningApi {
  let chromeHidden = 0;
  let autoPause: AutoPause | null = null;
  return {
    list: () =>
      listOffersPage(fetcher).then((page: OfferPage) => {
        chromeHidden = page.chromeHidden;
        autoPause = page.autoPause;
        return page.offers;
      }),
    chromeHidden: () => chromeHidden,
    autoPause: () => autoPause,
    get: (ref) => readOffer(ref, fetcher),
    setDream: (ref, isDream) => setDream(ref, isDream, fetcher),
    hydrate: (ref, text, applyUrl) => hydrateOffer(ref, text, applyUrl, fetcher),
    confirmMatch: (ref, readId) => confirmMatch(ref, readId, fetcher),
    rejectMatch: (ref, readId, automatic) => rejectMatch(ref, readId, fetcher, automatic),
    brief: (ref) => readBrief(ref, fetcher),
    run: () => runWatcher(fetcher),
    watcher: () => readWatcher(fetcher),
    registry: registryApi(fetcher),
  };
}

export const SERVER_MORNING: MorningApi = morningApi((input, init) => fetch(input, init));

/** How often the queue is read again in the background while the page is visible: never faster. */
export const LIST_REFRESH_MS = 30_000;

/** Every Offer field the detail pane shows: when the row differs, the pane is read again. */
const PANE_FIELDS = [
  "title",
  "company",
  "location",
  "posted_date",
  "listing_url",
  "snippet",
  "hydration",
  "score",
  "score_band",
  "rationale",
  "matched",
  "missed",
  "target_language",
] as const satisfies readonly (keyof OfferSummary & keyof OfferDetail)[];

function paneStale(pane: OfferDetail, row: OfferSummary): boolean {
  return PANE_FIELDS.some(
    (field) => JSON.stringify(pane[field] ?? null) !== JSON.stringify(row[field] ?? null),
  );
}

/** The local dream flag of an Offer: in flight, or settled at a tick of the dream clock. */
interface LocalDream {
  isDream: boolean;
  pending: boolean;
  settledAt: number;
}

/** The last run's finish, as the server gave it: `null` before any run, `undefined` unknown. */
export type LastRun = string | null | undefined;

export interface MorningState {
  offers: OfferSummary[] | null;
  /** How many Offers are hidden as lines of a digest's layout (quick fix QF-1). */
  chromeHidden: number;
  /**
   * Why overnight generation is paused (story 9.4); `null` when it is not. A list read that fails
   * clears it (the error banner speaks instead); a background poll that fails keeps it, as it
   * keeps the rows.
   */
  autoPause: AutoPause | null;
  listError: string | null;
  selected: number | null;
  detail: OfferDetail | null;
  detailError: string | null;
  /** The selected Offer's Application Brief, once read; `null` for a snippet-only Offer. */
  brief: BriefView | null;
  /** Why the Brief could not be read; its retry is `reloadBrief`. */
  briefError: string | null;
  dreamError: string | null;
  running: boolean;
  watcherError: string | null;
  /** The polite status line: a manual run running or finished, or a paste stored; empty before any, or on a failure (the banner says it). */
  watcherStatus: string;
  lastRun: LastRun;
  /** The employers' careers sources found changed (story 8.5); empty when none, or before a read. */
  careersDegraded: readonly CareersDegraded[];
  /** A paste is being stored for the selected Offer. */
  hydrating: boolean;
  hydrateError: string | null;
  /** Moves once per stored paste of the selected Offer, after its detail is read again; 0 on each new pick. */
  hydratedTick: number;
  /**
   * The apply URL pasted alone for the selected Offer whose host is not declared (story 8.6b):
   * the server refused it with `apply_url_undeclared`, and the Brief proposes its entry in place
   * of the refusal; `null` otherwise.
   */
  undeclaredUrl: string | null;
  /** Sets the selected Offer's undeclared URL aside ("Annuler", or once declared). */
  clearUndeclared: () => void;
  select: (ref: number) => void;
  toggleDream: () => void;
  runNow: () => void;
  /** Read the queue again (the rail's retry). */
  reload: () => void;
  /** Read the selected Offer again (the detail's retry). */
  reloadDetail: () => void;
  /** Read the selected Offer's Brief again (the Brief's retry). */
  reloadBrief: () => void;
  /**
   * Read the selected Offer again quietly, keeping the pane (a generation ended, story 3.8B):
   * a failure keeps what the pane shows.
   */
  refreshDetail: () => void;
  /** Why the last `refreshDetail` failed; the pane keeps what it shows. */
  refreshError: string | null;
  /** Store the pasted full text of the selected Offer, and its apply URL when given. */
  hydrate: (text: string, applyUrl: string) => void;
  /** An answer to the selected Offer's found posting is in flight (story 8.4b). */
  matching: boolean;
  /** Why the last answer to the selected Offer's found posting failed. */
  matchError: string | null;
  /** The host whose found postings were all set aside for the selected Offer; `null` otherwise. */
  noMatchHost: string | null;
  /** Confirm the selected Offer's found posting. */
  confirmMatch: () => void;
  /** Set the selected Offer's found posting aside. */
  rejectMatch: () => void;
}

type MatchDecision = "confirm" | "reject";

/** A map with `ref` set to `value`, or removed when `value` is `null`. */
function withEntry<V>(map: ReadonlyMap<number, V>, ref: number, value: V | null): ReadonlyMap<number, V> {
  const next = new Map(map);
  if (value === null) next.delete(ref);
  else next.set(ref, value);
  return next;
}

function withDream<T extends OfferSummary>(offer: T, ref: number, isDream: boolean): T {
  return offer.display_no === ref ? { ...offer, is_dream: isDream } : offer;
}

export function useMorningList(api: MorningApi = SERVER_MORNING): MorningState {
  const [offers, setOffers] = useState<OfferSummary[] | null>(null);
  const [chromeHidden, setChromeHidden] = useState(0);
  const [autoPause, setAutoPause] = useState<AutoPause | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [detail, setDetail] = useState<OfferDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [brief, setBrief] = useState<BriefView | null>(null);
  const [briefError, setBriefError] = useState<string | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [dreamError, setDreamError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [watcherError, setWatcherError] = useState<string | null>(null);
  const [watcherStatus, setWatcherStatus] = useState("");
  const [lastRun, setLastRun] = useState<LastRun>(undefined);
  const [careersDegraded, setCareersDegraded] = useState<readonly CareersDegraded[]>([]);
  const [hydratingRefs, setHydratingRefs] = useState<ReadonlySet<number>>(new Set());
  const [hydrateErrors, setHydrateErrors] = useState<ReadonlyMap<number, string>>(new Map());
  const [hydratedTick, setHydratedTick] = useState(0);
  const [undeclaredUrls, setUndeclaredUrls] = useState<ReadonlyMap<number, string>>(new Map());
  const hydrateInFlight = useRef(new Set<number>());
  const [matchingRefs, setMatchingRefs] = useState<ReadonlySet<number>>(new Set());
  const [matchErrors, setMatchErrors] = useState<ReadonlyMap<number, string>>(new Map());
  const [noMatchHosts, setNoMatchHosts] = useState<ReadonlyMap<number, string>>(new Map());
  const matchInFlight = useRef(new Set<number>());
  const live = useRef(true);
  const picked = useRef<number | null>(null);
  const dreamSaves = useRef(new Map<number, number>());
  const localDreams = useRef(new Map<number, LocalDream>());
  /** Ticks once per settled dream save; a read records it when sent. */
  const dreamClock = useRef(0);
  const listReads = useRef(0);
  const listInFlight = useRef(0);
  const lastListRead = useRef(0);
  const watcherReads = useRef(0);
  const detailReads = useRef(0);
  const detailInFlight = useRef(0);
  const briefReads = useRef(0);
  const briefInFlight = useRef(0);
  /** The Offer whose quiet refresh was asked while a read was in flight: read once it settles. */
  const refreshQueued = useRef<number | null>(null);
  const runQueued = useRef<(ref: number) => void>(() => undefined);
  const shownBrief = useRef<BriefView | null>(null);
  const shown = useRef<OfferSummary[] | null>(null);
  const pane = useRef<OfferDetail | null>(null);
  const runInFlight = useRef(false);

  useEffect(() => {
    pane.current = detail;
  }, [detail]);

  useEffect(() => {
    shownBrief.current = brief;
  }, [brief]);

  /** `offer` as a read sent at `sentAt` gives it, with the local dream flag where it is newer. */
  const withLocalDream = useCallback(<T extends OfferSummary>(offer: T, sentAt: number): T => {
    const local = localDreams.current.get(offer.display_no);
    if (local === undefined || (!local.pending && sentAt >= local.settledAt)) return offer;
    return offer.is_dream === local.isDream ? offer : { ...offer, is_dream: local.isDream };
  }, []);

  /**
   * Read the queue; resolves with it, or `null` when it could not be read or a newer read
   * started meanwhile. A `background` failure keeps the last list and shows no banner.
   */
  const loadList = useCallback(
    ({ background = false } = {}): Promise<OfferSummary[] | null> => {
      listReads.current += 1;
      listInFlight.current += 1;
      const read = listReads.current;
      const sentAt = dreamClock.current;
      lastListRead.current = Date.now();
      const latest = (): boolean => live.current && listReads.current === read;
      return Promise.resolve()
        .then(() => api.list())
        .finally(() => {
          listInFlight.current -= 1;
        })
        .then(
          (loaded) => {
            if (!latest()) return null;
            setChromeHidden(api.chromeHidden?.() ?? 0);
            setAutoPause(api.autoPause?.() ?? null);
            const merged = loaded.map((offer) => withLocalDream(offer, sentAt));
            if (JSON.stringify(merged) !== JSON.stringify(shown.current)) {
              shown.current = merged;
              setOffers(merged);
            }
            setListError(null);
            return merged;
          },
          (err: unknown) => {
            if (!latest() || background) return null;
            setOffers((current) => current ?? []);
            setListError(offersNotLoaded(reasonOf(err)));
            setAutoPause(null); // unknown while the list fails: its banner says so, not a stale pause
            return null;
          },
        );
    },
    [api, withLocalDream],
  );

  const loadWatcher = useCallback((): Promise<void> => {
    watcherReads.current += 1;
    const read = watcherReads.current;
    return Promise.resolve()
      .then(() => api.watcher())
      .then(
        (state) => {
          if (live.current && watcherReads.current === read) {
            setLastRun(state.last_run?.finished_at ?? null);
            const degraded = state.careers_degraded;
            setCareersDegraded((current) =>
              JSON.stringify(current) === JSON.stringify(degraded) ? current : degraded,
            );
          }
        },
        () => {
          // The last run stays unknown; the empty state then omits its line.
        },
      );
  }, [api]);

  /**
   * Read Offer `ref`'s Brief. Only the latest Brief read is applied, and only while `ref` is
   * still picked. A `quiet` failure keeps the Brief and shows nothing but `onQuietFailure`.
   */
  /** Run the refresh queued while a read was in flight, once none is, for the Offer still picked. */
  const drainRefresh = useCallback((): void => {
    const queued = refreshQueued.current;
    if (queued === null || detailInFlight.current > 0 || briefInFlight.current > 0) return;
    refreshQueued.current = null;
    if (live.current && picked.current === queued) runQueued.current(queued);
  }, []);

  const readBriefOf = useCallback(
    (ref: number, quiet: boolean, onQuietFailure?: (message: string) => void): Promise<void> => {
      briefReads.current += 1;
      briefInFlight.current += 1;
      const read = briefReads.current;
      const latest = (): boolean =>
        live.current && briefReads.current === read && picked.current === ref;
      return Promise.resolve()
        .then(() => api.brief(ref))
        .finally(() => {
          briefInFlight.current -= 1;
        })
        .then(
          (loaded) => {
            if (!latest()) return;
            setBrief(loaded);
            setBriefError(null);
            setRefreshError(null);
          },
          (err: unknown) => {
            if (!latest()) return;
            if (quiet && shownBrief.current !== null) {
              onQuietFailure?.(briefNotLoaded(reasonOf(err)));
              return;
            }
            if (quiet) {
              // No Brief is shown: its banner says it, rather than a second one.
              setBriefError(briefNotLoaded(reasonOf(err)));
              return;
            }
            setBrief(null);
            setBriefError(briefNotLoaded(reasonOf(err)));
          },
        )
        .finally(drainRefresh);
    },
    [api, drainRefresh],
  );

  /**
   * Read Offer `ref`'s detail, then its Brief when it is hydrated. Only the latest detail read is applied, and only while `ref`
   * is still picked. A `quiet` failure keeps the pane and shows nothing but `onQuietFailure`.
   */
  const readDetail = useCallback(
    (ref: number, quiet: boolean, onQuietFailure?: (message: string) => void): Promise<void> => {
      detailReads.current += 1;
      detailInFlight.current += 1;
      const read = detailReads.current;
      const sentAt = dreamClock.current;
      const latest = (): boolean =>
        live.current && detailReads.current === read && picked.current === ref;
      return Promise.resolve()
        .then(() => api.get(ref))
        .finally(() => {
          detailInFlight.current -= 1;
        })
        .then(
          (loaded) => {
            if (!latest()) return undefined;
            setDetail(withLocalDream(loaded, sentAt));
            setDetailError(null);
            // A hydrated Offer's refresh settles with its Brief read.
            if (isHydrated(loaded.hydration)) return readBriefOf(ref, quiet, onQuietFailure);
            setRefreshError(null);
            briefReads.current += 1; // a Brief read still in flight is for a hydration since undone
            setBrief(null);
            setBriefError(null);
            return undefined;
          },
          (err: unknown) => {
            if (!latest()) return;
            if (quiet) {
              onQuietFailure?.(offerNotRefreshed(reasonOf(err)));
              return;
            }
            setDetail(null);
            setBrief(null);
            setDetailError(offerNotLoaded(reasonOf(err)));
          },
        )
        .finally(drainRefresh);
    },
    [api, readBriefOf, withLocalDream, drainRefresh],
  );

  useEffect(() => {
    runQueued.current = (ref) => void readDetail(ref, true, setRefreshError);
  }, [readDetail]);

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
      const same = picked.current === ref;
      picked.current = ref;
      setSelected(ref);
      if (!same) {
        setDetail(null);
        setBrief(null);
        setHydratedTick(0); // a paste stored for another pick moves no focus here
      }
      setBriefError(null);
      setDreamError(null);
      setDetailError(null);
      setRefreshError(null);
      void readDetail(ref, false);
    },
    [readDetail],
  );

  const applyDream = useCallback((ref: number, isDream: boolean) => {
    shown.current = shown.current?.map((offer) => withDream(offer, ref, isDream)) ?? null;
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
    const settle = (isDream: boolean): void => {
      dreamClock.current += 1;
      localDreams.current.set(ref, { isDream, pending: false, settledAt: dreamClock.current });
      applyDream(ref, isDream);
    };
    const settledAt = localDreams.current.get(ref)?.settledAt ?? 0;
    localDreams.current.set(ref, { isDream: next, pending: true, settledAt });
    applyDream(ref, next);
    setDreamError(null);
    Promise.resolve()
      .then(() => api.setDream(ref, next))
      .then(
        (stored) => {
          if (latest()) settle(stored.is_dream);
        },
        (err: unknown) => {
          if (!latest()) return;
          settle(!next);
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
      setBrief(null);
      setBriefError(null);
      setDetailError(null);
      setDreamError(null);
    },
    [select],
  );

  /** A silent background read of the queue and the Watcher state, when one is due. */
  const readInBackground = useCallback(() => {
    if (runInFlight.current || listInFlight.current > 0) return;
    if (document.visibilityState !== "visible") return;
    if (Date.now() - lastListRead.current < LIST_REFRESH_MS) return;
    const ref = picked.current;
    void Promise.all([loadList({ background: true }), loadWatcher()]).then(([loaded]) => {
      if (loaded === null || ref === null || picked.current !== ref || !live.current) return;
      if (detailInFlight.current > 0) return;
      const row = loaded.find((offer) => offer.display_no === ref);
      const shownDetail = pane.current;
      if (row === undefined) return;
      if (shownDetail === null || shownDetail.display_no !== ref || paneStale(shownDetail, row)) {
        readDetail(ref, true);
      }
    });
  }, [loadList, loadWatcher, readDetail]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = (): void => {
      const due = lastListRead.current + LIST_REFRESH_MS - Date.now();
      timer = setTimeout(
        () => {
          readInBackground();
          schedule();
        },
        due > 0 ? due : LIST_REFRESH_MS,
      );
    };
    schedule();
    const onReturn = (): void => readInBackground();
    window.addEventListener("focus", onReturn);
    document.addEventListener("visibilitychange", onReturn);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", onReturn);
      document.removeEventListener("visibilitychange", onReturn);
    };
  }, [readInBackground]);

  const runNow = useCallback(() => {
    if (running) return;
    runInFlight.current = true;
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
            setWatcherStatus(problem === null ? WATCHER_FINISHED : ""); // the banner says it
          }
          const [loaded] = await Promise.all([loadList(), loadWatcher()]);
          refreshPick(loaded);
        },
        (err: unknown) => {
          if (!live.current) return;
          setWatcherError(watcherNotRun(reasonOf(err)));
          setWatcherStatus(""); // only the banner carries a failure (2.9)
        },
      )
      .finally(() => {
        runInFlight.current = false;
        if (live.current) setRunning(false);
      });
  }, [api, loadList, loadWatcher, refreshPick, running]);

  const reload = useCallback(() => {
    void loadList();
  }, [loadList]);

  const reloadDetail = useCallback(() => {
    if (picked.current !== null) select(picked.current);
  }, [select]);

  const reloadBrief = useCallback(() => {
    if (picked.current !== null) void readBriefOf(picked.current, false);
  }, [readBriefOf]);

  const refreshDetail = useCallback(() => {
    if (picked.current === null) return;
    // A read in flight may have been sent before the change this refresh is for (an override
    // recorded meanwhile): one more read is queued for when it settles, never dropped.
    if (detailInFlight.current > 0 || briefInFlight.current > 0) {
      refreshQueued.current = picked.current;
      return;
    }
    void readDetail(picked.current, true, setRefreshError);
  }, [readDetail]);

  const hydrate = useCallback(
    (text: string, applyUrl: string) => {
      const ref = picked.current;
      if (ref === null || hydrateInFlight.current.has(ref)) return;
      const settle = (message: string | null): void => {
        setHydrateErrors((current) => {
          const next = new Map(current);
          if (message === null) next.delete(ref);
          else next.set(ref, message);
          return next;
        });
      };
      hydrateInFlight.current.add(ref);
      setHydratingRefs(new Set(hydrateInFlight.current));
      settle(null);
      setUndeclaredUrls((current) => withEntry(current, ref, null));
      Promise.resolve()
        .then(() => api.hydrate(ref, text, applyUrl))
        .then(
          async () => {
            if (!live.current) return;
            setWatcherStatus(HYDRATE_STORED);
            void loadList({ background: true });
            if (picked.current !== ref) return;
            await readDetail(ref, false);
            if (live.current && picked.current === ref) setHydratedTick((tick) => tick + 1);
          },
          (err: unknown) => {
            if (!live.current) return;
            const proposes =
              api.registry?.previewUrl !== undefined && api.registry.acceptUrl !== undefined;
            if (proposes && err instanceof ApiRequestError && err.code === APPLY_URL_UNDECLARED) {
              // Nothing reached the host: the Brief proposes its entry instead of a refusal.
              setUndeclaredUrls((current) => withEntry(current, ref, applyUrl.trim()));
              return;
            }
            settle(hydrateNotSaved(reasonOf(err)));
          },
        )
        .finally(() => {
          hydrateInFlight.current.delete(ref);
          if (live.current) setHydratingRefs(new Set(hydrateInFlight.current));
        });
    },
    [api, loadList, readDetail],
  );

  const decideMatch = useCallback(
    (decision: MatchDecision) => {
      const ref = picked.current;
      const shown = pane.current?.display_no === ref ? pane.current : null;
      // `Ce n'est pas elle` on a posting that confirmed itself rejects it the same way (9.3).
      const automatic = decision === "reject" && shown?.posting_match == null && shown?.auto_match != null;
      const shownMatch = automatic ? shown?.auto_match : shown?.posting_match;
      if (ref === null || shownMatch === null || shownMatch === undefined) return;
      if (matchInFlight.current.has(ref)) return;
      const { read_id: readId, host } = shownMatch;
      matchInFlight.current.add(ref);
      setMatchingRefs(new Set(matchInFlight.current));
      setMatchErrors((current) => withEntry(current, ref, null));
      Promise.resolve()
        .then(() =>
          decision === "confirm" ? api.confirmMatch(ref, readId) : api.rejectMatch(ref, readId, automatic),
        )
        .then(
          async (answered) => {
            if (!live.current) return;
            const stripGone = decision === "confirm" || answered.posting_match == null;
            setNoMatchHosts((current) =>
              withEntry(current, ref, decision === "reject" && stripGone ? host : null),
            );
            if (decision === "confirm") setWatcherStatus(MATCH_CONFIRMED);
            void loadList({ background: true });
            if (picked.current !== ref) return;
            await readDetail(ref, false);
            if (stripGone && live.current && picked.current === ref) {
              setHydratedTick((tick) => tick + 1);
            }
          },
          (err: unknown) => {
            if (!live.current) return;
            const reason = reasonOf(err);
            const rejected = automatic ? autoMatchNotRejected(reason) : matchNotRejected(reason);
            const message = decision === "confirm" ? matchNotConfirmed(reason) : rejected;
            setMatchErrors((current) => withEntry(current, ref, message));
            void loadList({ background: true });
            if (picked.current === ref) void readDetail(ref, true);
          },
        )
        .finally(() => {
          matchInFlight.current.delete(ref);
          if (live.current) setMatchingRefs(new Set(matchInFlight.current));
        });
    },
    [api, loadList, readDetail],
  );

  const clearUndeclared = useCallback(() => {
    const ref = picked.current;
    if (ref !== null) setUndeclaredUrls((current) => withEntry(current, ref, null));
  }, []);

  const confirmPostingMatch = useCallback(() => decideMatch("confirm"), [decideMatch]);
  const rejectPostingMatch = useCallback(() => decideMatch("reject"), [decideMatch]);

  return {
    offers,
    chromeHidden,
    autoPause,
    listError,
    selected,
    detail,
    detailError,
    brief,
    briefError,
    dreamError,
    running,
    watcherError,
    watcherStatus,
    lastRun,
    careersDegraded,
    hydrating: selected !== null && hydratingRefs.has(selected),
    hydrateError: selected === null ? null : (hydrateErrors.get(selected) ?? null),
    hydratedTick,
    undeclaredUrl: selected === null ? null : (undeclaredUrls.get(selected) ?? null),
    clearUndeclared,
    select,
    toggleDream,
    runNow,
    reload,
    reloadDetail,
    reloadBrief,
    refreshDetail,
    refreshError,
    hydrate,
    matching: selected !== null && matchingRefs.has(selected),
    matchError: selected === null ? null : (matchErrors.get(selected) ?? null),
    noMatchHost: selected === null ? null : (noMatchHosts.get(selected) ?? null),
    confirmMatch: confirmPostingMatch,
    rejectMatch: rejectPostingMatch,
  };
}
