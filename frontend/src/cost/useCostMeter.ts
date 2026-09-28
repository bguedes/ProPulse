/**
 * The cost meter's state: the latest reading of `GET /api/cost`, and the cost cap modal.
 *
 * - The reading is refreshed on mount; every 60 s while the document is visible (a hidden tab
 *   skips the tick); when the window regains focus; when a manual Watcher run settles (the
 *   caller calls `refresh`); and right after any request fails with `cost_cap_exceeded`.
 * - A failed read keeps the last value and shows no error; before any value, the chip reads
 *   `— / —`. Only the answer of the latest read is applied, so a late answer never overwrites
 *   a newer one.
 * - A `cost_cap_exceeded` refusal from the shared HTTP layer opens the modal; a second one
 *   while it is open changes nothing (no stacked modal).
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { type CostReading, readCost } from "../api/cost";
import { type Fetcher, onCostCapRefusal } from "../api/http";

/** How often the reading is refreshed while the page is visible: never faster. */
export const COST_REFRESH_MS = 60_000;

export interface CostApi {
  read: () => Promise<CostReading>;
}

/** The API over `fetcher`: the only request the cost meter sends. */
export function costApi(fetcher: Fetcher): CostApi {
  return { read: () => readCost(fetcher) };
}

export const SERVER_COST: CostApi = costApi((input, init) => fetch(input, init));

export interface CostMeterState {
  reading: CostReading | null;
  capOpen: boolean;
  refresh: () => void;
  dismissCap: () => void;
}

export function useCostMeter(api: CostApi = SERVER_COST): CostMeterState {
  const [reading, setReading] = useState<CostReading | null>(null);
  const [capOpen, setCapOpen] = useState(false);
  const live = useRef(true);
  const reads = useRef(0);

  const refresh = useCallback(() => {
    reads.current += 1;
    const read = reads.current;
    Promise.resolve()
      .then(() => api.read())
      .then(
        (loaded) => {
          if (live.current && reads.current === read) setReading(loaded);
        },
        () => {
          // The last value stays: the chip never shows an error.
        },
      );
  }, [api]);

  useEffect(() => {
    live.current = true;
    refresh();
    const tick = setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, COST_REFRESH_MS);
    window.addEventListener("focus", refresh);
    const unsubscribe = onCostCapRefusal(() => {
      if (!live.current) return;
      setCapOpen(true);
      refresh();
    });
    return () => {
      live.current = false;
      clearInterval(tick);
      window.removeEventListener("focus", refresh);
      unsubscribe();
    };
  }, [refresh]);

  const dismissCap = useCallback(() => setCapOpen(false), []);

  return { reading, capOpen, refresh, dismissCap };
}
