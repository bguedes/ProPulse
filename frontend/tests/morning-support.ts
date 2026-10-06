/**
 * A scripted app for the morning list: it answers the Offer and Watcher routes from memory and
 * logs every request, so a test can assert exactly what was sent.
 */
import type { BriefView } from "../src/api/brief";
import type { Fetcher } from "../src/api/http";
import type { FormRead } from "../src/api/formRead";
import type { PrefillOutcome, PrefillPress } from "../src/api/prefill";
import type { AtsTarget, ExpectedField, OfferDetail, PostingMatch } from "../src/api/offers";
import type { CareersDegraded } from "../src/api/watcher";
import { deferred, type Deferred } from "./support";

const OK = { ok: true, error: null, meta: {} };
/** The text the fake server "reads" from a URL pasted alone (story 8.4c). */
export const URL_READ_TEXT = "The posting read from the careers site.";

/** One expected field, anticipated and certain unless `changes` say otherwise. */
export function expectedField(
  label: string,
  changes: Partial<ExpectedField> = {},
): ExpectedField {
  return {
    label,
    kind: "identity",
    char_budget: 100,
    confidence: "anticipated",
    uncertain: false,
    value: "",
    budget_observed: false,
    ...changes,
  };
}

/** The list the server anticipates for a host it does not know: generic, every field uncertain. */
export function unknownFieldList(): AtsTarget {
  const uncertain = { uncertain: true };
  return {
    ats: "unknown",
    recognised: false,
    source: "anticipated",
    registry_version: "1",
    fallback: false,
    fields: [
      expectedField("First name", uncertain),
      expectedField("Last name", uncertain),
      expectedField("Email", { ...uncertain, kind: "contact", char_budget: 255 }),
      expectedField("Phone", { ...uncertain, kind: "contact", char_budget: 255 }),
      expectedField("CV", { ...uncertain, kind: "file", char_budget: 260 }),
      expectedField("LinkedIn", { ...uncertain, kind: "link", char_budget: 255 }),
      expectedField("Cover letter / motivation", {
        ...uncertain,
        kind: "open_question",
        char_budget: 2000,
      }),
      expectedField("Why this role", { ...uncertain, kind: "open_question", char_budget: 500 }),
    ],
  };
}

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
    is_hidden: false,
    auto_confirmed: false,
    is_aging: false,
    age_label: "2h",
    insufficient_text: false,
    field_list: unknownFieldList(),
    form_readability: { readable: false, reason: "no_apply_url", board: null },
    ...changes,
  };
}

/**
 * The Brief the server would answer for `row` with nothing generated: its score, its answers
 * and its job as the detail carries them, no CV and not complete.
 */
export function briefOf(row: OfferDetail, changes: Partial<BriefView> = {}): BriefView {
  const scored = row.score !== null && row.score !== undefined && row.score_band;
  return {
    display_no: row.display_no,
    title: row.title,
    company: row.company,
    location: row.location ?? null,
    hydration: row.hydration === "fetched" ? "snippet_only" : row.hydration,
    apply_url: row.apply_url ?? null,
    score: scored
      ? {
          score: row.score as number,
          band: row.score_band as NonNullable<OfferDetail["score_band"]>,
          rationale: row.rationale ?? "",
          matched: row.matched ?? [],
          missed: row.missed ?? [],
          target_language: row.target_language ?? "en",
          marker: null,
        }
      : null,
    cv: null,
    rejection: null,
    answers: row.answers === null || row.answers === undefined ? null : { views: row.answers, marker: null },
    field_list: row.field_list,
    form_readability: row.form_readability,
    job:
      row.job === null || row.job === undefined
        ? null
        : {
            ...row.job,
            summary: { cache_hit: false, tone_flags: 0, keyword_flags: 0, answers: 0, answer_flags: 0, answers_unchecked: 0, answers_drafted: 0, answers_kept: 0, answer_flags_new: 0, cost_capped: false, adapt_rejected: false },
          },
    complete: false,
    prefill_readiness: row.form_readability.readable ? "not_adapted" : "form_not_readable",
    latest_prefill: null,
    answers_stale: false,
    prefill_drafting_failed: false,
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
  /** When set, `POST /api/offers/{n}/hydrate` refuses with this code and message. */
  hydrateRefusal: { status: number; code: string; message: string } | null;
  /** When set, `POST /api/offers/{n}/hydrate` waits for it before answering. */
  hydrateGate: Deferred<void> | null;
  /** The Brief `GET /api/offers/{n}/brief` answers for `n`; `briefOf` its Offer otherwise. */
  briefs: Map<number, BriefView>;
  /** When set, `GET /api/offers/{n}/brief` fails with a store error. */
  failBrief: boolean;
  /**
   * What `POST .../posting-match/reject` proposes next for an Offer, in order; once empty, none
   * is left and the Offer goes back to `snippet_only` (story 8.4b).
   */
  nextMatches: Map<number, PostingMatch[]>;
  /** When set, both `posting-match` routes refuse with this code and message. */
  matchRefusal: { status: number; code: string; message: string } | null;
  /** When set, both `posting-match` routes wait for it before answering. */
  matchGate: Deferred<void> | null;
  /** The careers sources `GET /api/watcher` reports as changed (story 8.5). */
  careersDegraded: CareersDegraded[];
  /** `meta.chrome_hidden` of `GET /api/offers`: Offers hidden as digest lines (QF-1). */
  chromeHidden: number;
  /** `meta.auto_generation` of `GET /api/offers`: why overnight generation pauses (9.4). */
  autoGeneration: unknown;
}

/** A found posting on Thales' careers site, its read numbered by its rank. */
export function postingMatch(rank = 1, changes: Partial<PostingMatch> = {}): PostingMatch {
  return {
    read_id: `01900000-0000-7000-8000-${String(900 + rank).padStart(12, "0")}`,
    host: "careers.thalesgroup.com",
    title: `Architecte IA ${rank}`,
    location: "Paris",
    rank,
    ...changes,
  };
}

/** A `fetched` Offer: snippet only on the server, its found posting `match` awaiting the user. */
export function fetchedOffer(displayNo: number, match: PostingMatch = postingMatch()): OfferDetail {
  return offer(displayNo, { hydration: "fetched", description: null, posting_match: match });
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
    hydrateRefusal: null,
    hydrateGate: null,
    briefs: new Map(),
    failBrief: false,
    nextMatches: new Map(),
    matchRefusal: null,
    matchGate: null,
    careersDegraded: [],
    chromeHidden: 0,
    autoGeneration: null,
  };
  app.fetcher = async (input, init) => {
    const method = init?.method ?? "GET";
    app.log.push(`${method} ${input}`);
    if (typeof init?.body === "string") app.bodies.push(JSON.parse(init.body));
    const detail = /^\/api\/offers\/(\d+)$/.exec(input);
    const dream = /^\/api\/offers\/(\d+)\/dream$/.exec(input);
    const hydrate = /^\/api\/offers\/(\d+)\/hydrate$/.exec(input);
    const brief = /^\/api\/offers\/(\d+)\/brief$/.exec(input);
    const match = /^\/api\/offers\/(\d+)\/posting-match\/(confirm|reject)$/.exec(input);
    if (method === "POST" && match !== null) {
      await app.matchGate?.promise;
      const refusal = app.matchRefusal;
      if (refusal !== null) return failure(refusal.status, refusal.code, refusal.message);
      const ref = Number(match[1]);
      const sent = JSON.parse(String(init?.body)) as { read_id: string; kind?: string };
      const before = app.offers.find((row) => row.display_no === ref);
      if (before === undefined) return failure(404, "offer_not_found", "no Offer has this number");
      // `Ce n'est pas elle` names the posting that confirmed itself (story 9.3).
      const automatic =
        match[2] === "reject" && sent.kind === "auto_confirmed" && before.auto_match?.read_id === sent.read_id;
      if (before.posting_match?.read_id !== sent.read_id && !automatic) {
        return failure(409, "posting_match_changed", "the posting found has changed since it was shown");
      }
      let after: OfferDetail;
      if (match[2] === "confirm" && before.posting_match) {
        after = {
          ...before,
          hydration: "driven",
          description: `The posting read on ${before.posting_match.host}.`,
          apply_url: `https://${before.posting_match.host}/apply/${ref}`,
          posting_match: null,
        };
      } else {
        const [next, ...rest] = app.nextMatches.get(ref) ?? [];
        app.nextMatches.set(ref, rest);
        const back = automatic
          ? { description: null, apply_url: null, auto_match: null, auto_confirmed: false }
          : {};
        after =
          next === undefined
            ? { ...before, ...back, hydration: "snippet_only", posting_match: null }
            : { ...before, ...back, hydration: "fetched", posting_match: next };
      }
      app.offers = app.offers.map((row) => (row.display_no === ref ? after : row));
      const data =
        match[2] === "confirm"
          ? { previous_hydration: "snippet_only", application_created: true, offer: after }
          : after;
      return json(200, { ...OK, data });
    }
    if (method === "GET" && brief !== null) {
      if (app.failBrief) return failure(500, "store_unavailable", "the encrypted store failed");
      const ref = Number(brief[1]);
      const found = app.offers.find((row) => row.display_no === ref);
      if (found === undefined) return failure(404, "offer_not_found", "no Offer has this number");
      return json(200, { ...OK, data: app.briefs.get(ref) ?? briefOf(found) });
    }
    if (method === "GET" && input === "/api/offers") {
      if (app.failList) return failure(500, "store_unavailable", "the encrypted store failed");
      const rows = app.offers.map(
        ({ description: _, apply_url: __, field_list: ___, posting_match: ____, auto_match: _____, ...row }) =>
          row,
      );
      const meta = { hidden: 0, chrome_hidden: app.chromeHidden, auto_generation: app.autoGeneration };
      return json(200, { ...OK, data: rows, meta });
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
    if (method === "POST" && hydrate !== null) {
      await app.hydrateGate?.promise;
      const refusal = app.hydrateRefusal;
      if (refusal !== null) return failure(refusal.status, refusal.code, refusal.message);
      const ref = Number(hydrate[1]);
      const sent = JSON.parse(String(init?.body)) as { text: string; apply_url: string | null };
      const before = app.offers.find((row) => row.display_no === ref);
      if (before === undefined) return failure(404, "offer_not_found", "no Offer has this number");
      // A URL alone is read by the server (story 8.4c): the Offer becomes driven.
      const fromUrl = sent.text.trim() === "" && sent.apply_url !== null;
      const after: OfferDetail = {
        ...before,
        hydration: fromUrl ? "driven" : "pasted",
        description: fromUrl ? URL_READ_TEXT : sent.text,
        ...(sent.apply_url === null ? {} : { apply_url: sent.apply_url }),
      };
      app.offers = app.offers.map((row) => (row.display_no === ref ? after : row));
      const data = {
        previous_hydration: before.hydration,
        application_created: before.hydration === "snippet_only",
        offer: after,
      };
      return json(200, { ...OK, data });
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
          careers_degraded: app.careersDegraded,
        },
      });
    }
    return failure(404, "not_found", `no route ${method} ${input}`);
  };
  return app;
}

export { deferred };

/** An `ok` read that stored the form's list, as a press answers it. */
export function readOk(): FormRead {
  return {
    status: "ok",
    field_list: {
      ...offer(7).field_list,
      source: "observed",
      observed_host: "jobs.lever.co",
      observed_at: "2026-10-06T07:59:00.000Z",
      fields: [],
    },
    stored: true,
    note: null,
    banner: null,
    remedy_code: null,
    wall_markers: [],
    refused_as: null,
    empty_count: 0,
  };
}

/** A press that read the form, then filled it with `prefill`. */
export function filledPress(prefill: PrefillOutcome): PrefillPress {
  return { step: "read_then_fill", result: "filled", read: readOk(), prefill, job_id: null, joined: false, queued_after: false };
}
