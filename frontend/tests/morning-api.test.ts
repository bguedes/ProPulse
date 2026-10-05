import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiRequestError, type Fetcher, REQUEST_TIMEOUT_MS } from "../src/api/http";
import { listOffers, readOffer } from "../src/api/offers";
import { readWatcher, runWatcher, WATCHER_RUN_TIMEOUT_MS } from "../src/api/watcher";
import { offer } from "./morning-support";

const OK = { ok: true, error: null, meta: {} };

function answer(data: unknown): Fetcher {
  return vi.fn(() =>
    Promise.resolve(
      new Response(JSON.stringify({ ...OK, data }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

/** A fetcher that never answers, but rejects once its signal aborts. */
function hanging(signals: AbortSignal[]): Fetcher {
  return (_input, init) =>
    new Promise<Response>((_, reject) => {
      const signal = init?.signal;
      if (signal === undefined || signal === null) return;
      signals.push(signal);
      signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("deadlines", () => {
  it("aborts a read after 30 s with a readable error", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const pending = listOffers(hanging(signals));
    const settled = pending.catch((err: unknown) => err);

    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - 1);
    expect(signals[0]?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);

    const err = await settled;
    expect(err).toBeInstanceOf(ApiRequestError);
    expect((err as ApiRequestError).code).toBe("timeout");
    expect((err as ApiRequestError).message).toBe("the app did not answer in time");
    expect(signals[0]?.aborted).toBe(true);
  });

  it("gives a manual Watcher run 15 minutes", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const settled = runWatcher(hanging(signals)).catch((err: unknown) => err);

    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS * 2);
    expect(signals[0]?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(WATCHER_RUN_TIMEOUT_MS);

    expect(WATCHER_RUN_TIMEOUT_MS).toBe(15 * 60 * 1000);
    expect(((await settled) as ApiRequestError).code).toBe("timeout");
  });

  it("times out a fetcher that ignores its signal too", async () => {
    vi.useFakeTimers();
    const settled = readWatcher(() => new Promise<Response>(() => undefined)).catch(
      (err: unknown) => err,
    );

    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);

    expect(((await settled) as ApiRequestError).code).toBe("timeout");
  });
});

describe("validation", () => {
  const { description: _, ...row } = offer(1, { score: 90, score_band: "high" });

  it("reads a valid list and detail", async () => {
    await expect(listOffers(answer([row]))).resolves.toHaveLength(1);
    await expect(readOffer(1, answer(offer(1)))).resolves.toMatchObject({ display_no: 1 });
    await expect(readOffer(1, answer(offer(1, { description: null })))).resolves.toMatchObject({
      description: null,
    });
  });

  it.each([
    ["an unknown band", { score_band: "stellar" }],
    ["a band without a score", { score: null }],
    ["an unknown hydration", { hydration: "scraped" }],
    ["an unknown source", { source: "indeed" }],
    ["a non-numeric score", { score: "90" }],
    ["a non-string age", { age_label: 2 }],
    ["an unknown pause reason", { paused: { reason: "tired", retry_on: "2026-10-01" } }],
    ["a pause that is not an object", { paused: "cost_cap" }],
    ["a pause with a retry that is not a date", { paused: { reason: "cost_cap", retry_on: "soon" } }],
    ["a pause without its retry date", { paused: { reason: "precondition" } }],
    ["a pause with a null retry date", { paused: { reason: "cost_cap", retry_on: null } }],
  ])("refuses a row with %s", async (_, change) => {
    await expect(listOffers(answer([{ ...row, ...change }]))).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it.each([
    ["without it", undefined],
    ["as a string", "true"],
    ["as null", null],
  ])("refuses a row whose thin-text flag is missing or not a boolean: %s", async (_, flag) => {
    const { insufficient_text: __, ...bare } = row;
    const sent = flag === undefined ? bare : { ...bare, insufficient_text: flag };
    await expect(listOffers(answer([sent]))).rejects.toMatchObject({ code: "unreadable" });
  });

  it("reads a paused row with its retry date", async () => {
    const { description: __, ...unscored } = offer(2);
    const paused = [
      { ...unscored, paused: { reason: "cost_cap", retry_on: "2026-10-01" } },
      { ...unscored, display_no: 3, paused: { reason: "precondition", retry_on: "2026-10-01" } },
    ];
    await expect(listOffers(answer(paused))).resolves.toHaveLength(2);
  });

  it("refuses a detail without its description", async () => {
    await expect(readOffer(1, answer(row))).rejects.toMatchObject({ code: "unreadable" });
  });

  it("refuses an unknown Watcher status or Source state", async () => {
    const run = { status: "exploded", finished_at: "2026-09-25T06:00:00Z", remedy: null };
    await expect(runWatcher(answer(run))).rejects.toMatchObject({ code: "unreadable" });
    const state = { source_state: "sideways", last_run: null };
    await expect(readWatcher(answer(state))).rejects.toMatchObject({ code: "unreadable" });
  });
});
