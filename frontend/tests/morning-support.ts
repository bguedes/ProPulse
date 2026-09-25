/**
 * A scripted app for the morning list: it answers the Offer and Watcher routes from memory and
 * logs every request, so a test can assert exactly what was sent.
 */
import type { Fetcher } from "../src/api/http";
import type { OfferDetail } from "../src/api/offers";
import { deferred, type Deferred } from "./support";

const OK = { ok: true, error: null, meta: {} };

export function offer(displayNo: number, changes: Partial<OfferDetail> = {}): OfferDetail {
  return {
    id: `01900000-0000-7000-8000-${String(displayNo).padStart(12, "0")}`,
    display_no: displayNo,
    source: "linkedin",
    native_id: `native-${displayNo}`,
    title: `Role ${displayNo}`,
    company: `Company ${displayNo}`,
    location: "Paris",
    posted_date: null,
    listing_url: `https://www.linkedin.com/jobs/view/${displayNo}`,
    snippet: `Snippet ${displayNo}.`,
    fingerprint: "0123456789abcdef",
    hydration: "snippet_only",
    description: `Description ${displayNo}.`,
    first_seen_at: "2026-09-25T04:00:00.000Z",
    is_dream: false,
    is_aging: false,
    age_label: "2h",
    ...changes,
  };
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function failure(status: number, code: string, message: string): Response {
  return json(status, { ok: false, data: null, error: { code, message }, meta: {} });
}

export interface FakeApp {
  fetcher: Fetcher;
  log: string[];
  bodies: unknown[];
  offers: OfferDetail[];
  lastRun: string | null;
  failDream: boolean;
  /** When set for a number, `GET /api/offers/{n}` waits for it before answering. */
  detailGates: Map<number, Deferred<void>>;
  /** When set, each `PUT .../dream` waits for the next gate; resolve it with `true` to fail. */
  dreamGates: Deferred<boolean>[] | null;
  failList: boolean;
  failWatcher: boolean;
  /** `finished_at` of the last run as `GET /api/watcher` answers it, overriding `lastRun`. */
  rawFinishedAt: string | null;
  runStatus: string;
  runRemedy: string | null;
  /** When set, `POST /api/watcher/run` waits for it; resolve it with a status to answer. */
  runGate: Deferred<number> | null;
  /** Replaces the queue once the next run answers. */
  afterRun: OfferDetail[] | null;
}

export function fakeApp(offers: OfferDetail[], { lastRun = null as string | null } = {}): FakeApp {
  const app: FakeApp = {
    fetcher: async () => json(500, {}),
    log: [],
    bodies: [],
    offers,
    lastRun,
    failDream: false,
    detailGates: new Map(),
    dreamGates: null,
    failList: false,
    failWatcher: false,
    rawFinishedAt: null,
    runStatus: "ok",
    runRemedy: null,
    runGate: null,
    afterRun: null,
  };
  app.fetcher = async (input, init) => {
    const method = init?.method ?? "GET";
    app.log.push(`${method} ${input}`);
    if (typeof init?.body === "string") app.bodies.push(JSON.parse(init.body));
    const detail = /^\/api\/offers\/(\d+)$/.exec(input);
    const dream = /^\/api\/offers\/(\d+)\/dream$/.exec(input);
    if (method === "GET" && input === "/api/offers") {
      if (app.failList) return failure(500, "store_unavailable", "the encrypted store failed");
      const rows = app.offers.map(({ description: _, ...row }) => row);
      return json(200, { ...OK, data: rows, meta: { hidden: 0 } });
    }
    if (method === "GET" && detail !== null) {
      await app.detailGates.get(Number(detail[1]))?.promise;
      const found = app.offers.find((row) => row.display_no === Number(detail[1]));
      return found === undefined
        ? failure(404, "offer_not_found", "no Offer has this id or number")
        : json(200, { ...OK, data: found });
    }
    if (method === "PUT" && dream !== null) {
      const gate = app.dreamGates?.shift();
      const failGated = gate === undefined ? false : await gate.promise;
      if (app.failDream || failGated) {
        return failure(500, "store_unavailable", "the encrypted store failed");
      }
      const ref = Number(dream[1]);
      const wanted = (JSON.parse(String(init?.body)) as { is_dream: boolean }).is_dream;
      app.offers = app.offers.map((row) =>
        row.display_no === ref ? { ...row, is_dream: wanted } : row,
      );
      return json(200, { ...OK, data: app.offers.find((row) => row.display_no === ref) });
    }
    if (method === "POST" && input === "/api/watcher/run") {
      const status = app.runGate === null ? 200 : await app.runGate.promise;
      if (status === 409) {
        return failure(409, "watcher_busy", "a run is in progress; retry in a minute");
      }
      if (app.afterRun !== null) app.offers = app.afterRun;
      app.lastRun = "2026-09-25T16:00:05Z";
      const run = {
        id: "01900000-0000-7000-8000-000000000999",
        started_at: "2026-09-25T16:00:00Z",
        finished_at: app.lastRun,
        trigger: "manual",
        status: app.runStatus,
        remedy: app.runRemedy,
      };
      return json(200, { ...OK, data: run });
    }
    if (method === "GET" && input === "/api/watcher") {
      if (app.failWatcher) return failure(500, "store_unavailable", "the encrypted store failed");
      const last =
        app.lastRun === null
          ? null
          : {
              id: "01900000-0000-7000-8000-000000000998",
              started_at: app.lastRun,
              finished_at: app.rawFinishedAt ?? app.lastRun,
              trigger: "schedule",
              status: "ok",
              remedy: null,
            };
      return json(200, {
        ...OK,
        data: {
          source_state: last === null ? "never_run" : "ok",
          last_run: last,
          last_successful_pull: app.lastRun,
          remedy: null,
          schedule_running: true,
          next_run: "2026-09-25T16:00:00Z",
        },
      });
    }
    return failure(404, "not_found", `no route ${method} ${input}`);
  };
  return app;
}

export { deferred };
