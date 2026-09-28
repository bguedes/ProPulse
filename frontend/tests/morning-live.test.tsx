/**
 * The morning list stays live (epic-2 retro A3): the queue and the Watcher state are read again
 * in the background, silently, never faster than `LIST_REFRESH_MS`.
 */
import { act, render, renderHook, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { OfferSummary } from "../src/api/offers";
import type { WatcherState } from "../src/api/watcher";
import { WATCHER_FINISHED, WATCHER_RUNNING } from "../src/copy/offers";
import { LIST_REFRESH_MS, type MorningApi, morningApi, useMorningList } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { deferred, type Deferred, fakeSettings, greenOnboarding, osColourScheme } from "./support";

let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", {
  configurable: true,
  get: () => visibility,
});

afterEach(() => {
  vi.useRealTimers();
  visibility = "visible";
});

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function mounted(api: MorningApi) {
  vi.useFakeTimers();
  const hook = renderHook(() => useMorningList(api));
  await flush();
  return hook;
}

function listReads(app: FakeApp): number {
  return app.log.filter((line) => line === "GET /api/offers").length;
}

function detailReads(app: FakeApp, ref: number): number {
  return app.log.filter((line) => line === `GET /api/offers/${ref}`).length;
}

function queue(): FakeApp {
  return fakeApp([offer(41, { score: 94, score_band: "high" }), offer(42)]);
}

describe("the background read", () => {
  it("reads the queue and the Watcher again every interval, never faster", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));
    expect(listReads(app)).toBe(1);

    app.offers = [...app.offers, offer(43, { score: 80, score_band: "high" })];
    app.lastRun = "2026-09-26T06:00:05Z";
    await flush(LIST_REFRESH_MS - 1);
    expect(listReads(app)).toBe(1);
    await flush(1);

    expect(listReads(app)).toBe(2);
    expect(app.log.filter((line) => line === "GET /api/watcher")).toHaveLength(2);
    expect(result.current.offers?.map((row) => row.display_no)).toEqual([41, 42, 43]);
    expect(result.current.lastRun).toBe("2026-09-26T06:00:05Z");
    expect(result.current.listError).toBeNull();
    expect(result.current.watcherStatus).toBe("");
  });

  it("shows a Score as soon as it settles", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));

    app.offers = app.offers.map((row) =>
      row.display_no === 42 ? { ...row, score: 70, score_band: "mid" } : row,
    );
    await flush(LIST_REFRESH_MS);

    expect(result.current.offers?.find((row) => row.display_no === 42)?.score).toBe(70);
  });

  it("skips the ticks while the document is hidden", async () => {
    const app = queue();
    await mounted(morningApi(app.fetcher));

    visibility = "hidden";
    await flush(LIST_REFRESH_MS * 3);
    expect(listReads(app)).toBe(1);
    visibility = "visible";
    await flush(LIST_REFRESH_MS);

    expect(listReads(app)).toBe(2);
  });

  it("reads on focus only when the last read is at least an interval old", async () => {
    const app = queue();
    await mounted(morningApi(app.fetcher));

    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(listReads(app)).toBe(1);

    visibility = "hidden";
    await flush(LIST_REFRESH_MS);
    visibility = "visible";
    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(listReads(app)).toBe(2);
  });

  it("skips the ticks while a manual run is in progress", async () => {
    const app = queue();
    app.runGate = deferred<number>();
    const { result } = await mounted(morningApi(app.fetcher));

    act(() => result.current.runNow());
    await flush(LIST_REFRESH_MS * 2);
    expect(listReads(app)).toBe(1);
    expect(result.current.running).toBe(true);
    await act(async () => {
      app.runGate?.resolve(200);
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(listReads(app)).toBe(2);
    expect(result.current.running).toBe(false);
  });
});

describe("a background failure", () => {
  it("keeps the last list and raises no banner", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));

    app.failList = true;
    app.failWatcher = true;
    await flush(LIST_REFRESH_MS);

    expect(listReads(app)).toBe(2);
    expect(result.current.offers?.map((row) => row.display_no)).toEqual([41, 42]);
    expect(result.current.listError).toBeNull();
  });

  it("clears an earlier list error once a background read succeeds", async () => {
    const app = queue();
    app.failList = true;
    const { result } = await mounted(morningApi(app.fetcher));
    expect(result.current.listError).not.toBeNull();

    app.failList = false;
    await flush(LIST_REFRESH_MS);

    expect(result.current.listError).toBeNull();
    expect(result.current.offers).toHaveLength(2);
  });
});

describe("the selection", () => {
  async function picked(app: FakeApp, ref: number) {
    const hook = await mounted(morningApi(app.fetcher));
    act(() => hook.result.current.select(ref));
    await flush();
    expect(hook.result.current.detail?.display_no).toBe(ref);
    return hook;
  }

  it("reads the detail again, without clearing it, when the row's Score changed", async () => {
    const app = queue();
    const gate = deferred<void>();
    const { result } = await picked(app, 42);

    app.offers = app.offers.map((row) =>
      row.display_no === 42 ? { ...row, score: 70, score_band: "mid", rationale: "Fits." } : row,
    );
    app.detailGates.set(42, gate);
    await flush(LIST_REFRESH_MS);
    expect(detailReads(app, 42)).toBe(2);
    expect(result.current.detail?.display_no).toBe(42); // still shown while the read waits
    await act(async () => {
      gate.resolve();
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.detail?.score).toBe(70);
    expect(result.current.detailError).toBeNull();
  });

  it("does not read the detail again when the row did not change", async () => {
    const app = queue();
    await picked(app, 41);

    await flush(LIST_REFRESH_MS * 2);

    expect(detailReads(app, 41)).toBe(1);
  });

  it("keeps the pane when the quiet detail read fails", async () => {
    const app = queue();
    let failDetail = false;
    const base = morningApi(app.fetcher);
    const api: MorningApi = {
      ...base,
      get: (ref) => (failDetail ? Promise.reject(new Error("down")) : base.get(ref)),
    };
    const { result } = await mounted(api);
    act(() => result.current.select(42));
    await flush();

    failDetail = true;
    app.offers = app.offers.map((row) =>
      row.display_no === 42 ? { ...row, score: 70, score_band: "mid" } : row,
    );
    await flush(LIST_REFRESH_MS);

    expect(result.current.offers?.find((row) => row.display_no === 42)?.score).toBe(70);
    expect(result.current.detail?.display_no).toBe(42);
    expect(result.current.detailError).toBeNull();
  });

  it("keeps the pane open when the Offer left the queue", async () => {
    const app = queue();
    const { result } = await picked(app, 42);

    app.offers = app.offers.filter((row) => row.display_no !== 42);
    await flush(LIST_REFRESH_MS);

    expect(detailReads(app, 42)).toBe(1);
    expect(result.current.offers?.map((row) => row.display_no)).toEqual([41]);
    expect(result.current.selected).toBe(42);
    expect(result.current.detail?.display_no).toBe(42);
  });

  it("keeps a dream flag whose save is still in flight", async () => {
    const app = queue();
    const save = deferred<boolean>();
    const base = morningApi(app.fetcher);
    const api: MorningApi = {
      ...base,
      setDream: (ref, isDream) => save.promise.then(() => base.setDream(ref, isDream)),
    };
    const { result } = await mounted(api);
    act(() => result.current.select(42));
    await flush();

    act(() => result.current.toggleDream());
    await flush(LIST_REFRESH_MS); // the server still says "not a dream"

    expect(result.current.offers?.find((row) => row.display_no === 42)?.is_dream).toBe(true);
    await act(async () => {
      save.resolve(true);
      await vi.advanceTimersByTimeAsync(0);
    });
    await flush(LIST_REFRESH_MS);
    expect(result.current.offers?.find((row) => row.display_no === 42)?.is_dream).toBe(true);
    expect(result.current.detail?.is_dream).toBe(true);
    expect(result.current.dreamError).toBeNull();
  });
});

describe("late answers", () => {
  it("drops a background answer that a newer read overtook", async () => {
    const answers: Deferred<OfferSummary[]>[] = [];
    const app = queue();
    const api: MorningApi = {
      ...morningApi(app.fetcher),
      list: () => {
        const answer = deferred<OfferSummary[]>();
        answers.push(answer);
        return answer.promise;
      },
    };
    const { result } = await mounted(api);
    await act(async () => {
      answers[0]?.resolve([offer(1)]);
      await vi.advanceTimersByTimeAsync(0);
    });

    await flush(LIST_REFRESH_MS); // background read #2 waits
    act(() => result.current.reload()); // read #3
    await flush();
    expect(answers).toHaveLength(3);
    await act(async () => {
      answers[2]?.resolve([offer(3)]);
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      answers[1]?.resolve([offer(2)]);
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.offers?.map((row) => row.display_no)).toEqual([3]);
  });
});

function hanging(): MorningApi {
  const app = queue();
  return { ...morningApi(app.fetcher), list: () => new Promise<OfferSummary[]>(() => {}) };
}

describe("a slow server", () => {
  it("names a mount read that never answers, instead of an endless skeleton", async () => {
    const app = queue();
    const { result } = await mounted({
      ...morningApi(app.fetcher),
      list: () => morningApi(() => new Promise<Response>(() => {})).list(),
    });

    await flush(LIST_REFRESH_MS * 4);

    expect(result.current.listError).not.toBeNull();
    expect(result.current.offers).not.toBeNull();
  });

  it("sends no background read while another read of the queue is in flight", async () => {
    let reads = 0;
    const api = { ...hanging(), list: () => ((reads += 1), new Promise<OfferSummary[]>(() => {})) };
    await mounted(api);

    await flush(LIST_REFRESH_MS * 3);

    expect(reads).toBe(1);
  });

  it("shows the failure of a Retry that a tick would have overtaken", async () => {
    const app = queue();
    const base = morningApi(app.fetcher);
    const hung = morningApi(() => new Promise<Response>(() => {}));
    let hang = false;
    const api = { ...base, list: () => (hang ? hung.list() : base.list()) };
    const { result } = await mounted(api);

    hang = true;
    await flush(1_000);
    act(() => result.current.reload()); // its deadline falls after the next tick
    await flush(LIST_REFRESH_MS * 2);

    expect(result.current.listError).not.toBeNull();
    expect(result.current.offers?.map((row) => row.display_no)).toEqual([41, 42]);
  });
});

describe("never faster than the interval", () => {
  it("waits a full interval after a Retry", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));

    await flush(LIST_REFRESH_MS - 1_000);
    act(() => result.current.reload());
    await flush(1_000); // the first tick falls 1 s after the Retry
    expect(listReads(app)).toBe(2);
    await flush(LIST_REFRESH_MS - 1_000 - 1);
    expect(listReads(app)).toBe(2);
    await flush(1);

    expect(listReads(app)).toBe(3);
  });

  it("waits a full interval after a read on focus", async () => {
    const app = queue();
    await mounted(morningApi(app.fetcher));

    visibility = "hidden";
    await flush(LIST_REFRESH_MS + LIST_REFRESH_MS / 2);
    visibility = "visible";
    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(listReads(app)).toBe(2);
    await flush(LIST_REFRESH_MS / 2);
    expect(listReads(app)).toBe(2);
    await flush(LIST_REFRESH_MS / 2);

    expect(listReads(app)).toBe(3);
  });

  it("counts a background read too before a focus read", async () => {
    const app = queue();
    await mounted(morningApi(app.fetcher));

    await flush(LIST_REFRESH_MS);
    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(listReads(app)).toBe(2);
  });

  it("reads when the page becomes visible again", async () => {
    const app = queue();
    await mounted(morningApi(app.fetcher));

    visibility = "hidden";
    await flush(LIST_REFRESH_MS * 2);
    visibility = "visible";
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(listReads(app)).toBe(2);
  });

  it("resumes after a manual run", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));

    act(() => result.current.runNow());
    await flush();
    expect(listReads(app)).toBe(2);
    await flush(LIST_REFRESH_MS);

    expect(listReads(app)).toBe(3);
  });

  it("stops on unmount", async () => {
    const app = queue();
    const { unmount } = await mounted(morningApi(app.fetcher));

    unmount();
    await flush(LIST_REFRESH_MS * 2);
    window.dispatchEvent(new FocusEvent("focus"));
    document.dispatchEvent(new Event("visibilitychange"));

    expect(listReads(app)).toBe(1);
  });

  it("keeps the list on screen, not a skeleton, while a background read waits", async () => {
    const app = queue();
    const gate = deferred<void>();
    const base = morningApi(app.fetcher);
    let reads = 0;
    const api = { ...base, list: () => ((reads += 1), reads === 2 ? gate.promise.then(base.list) : base.list()) };
    const { result } = await mounted(api);

    await flush(LIST_REFRESH_MS);

    expect(reads).toBe(2);
    expect(result.current.offers?.map((row) => row.display_no)).toEqual([41, 42]);
    expect(result.current.running).toBe(false);
  });
});

describe("the pane follows the row", () => {
  async function picked(app: FakeApp, ref: number, api: MorningApi = morningApi(app.fetcher)) {
    const hook = await mounted(api);
    act(() => hook.result.current.select(ref));
    await flush();
    return hook;
  }

  function change(app: FakeApp, ref: number, changes: Partial<ReturnType<typeof offer>>): void {
    app.offers = app.offers.map((row) => (row.display_no === ref ? { ...row, ...changes } : row));
  }

  it.each([
    ["the hydration", { hydration: "driven" as const, description: "Full." }],
    ["the title", { title: "Lead Role 42", description: "Full." }],
    ["the rationale", { rationale: "Fits.", description: "Full." }],
  ])("reads the detail again when %s alone changed", async (_, changes) => {
    const app = queue();
    const { result } = await picked(app, 42);

    change(app, 42, changes);
    await flush(LIST_REFRESH_MS);

    expect(result.current.detail?.description).toBe("Full.");
  });

  it("tries again at the next tick after a quiet read failed", async () => {
    const app = queue();
    let failDetail = false;
    const base = morningApi(app.fetcher);
    const api = { ...base, get: (ref: number) => (failDetail ? Promise.reject(new Error("down")) : base.get(ref)) };
    const { result } = await picked(app, 42, api);

    failDetail = true;
    change(app, 42, { score: 70, score_band: "mid" });
    await flush(LIST_REFRESH_MS);
    expect(result.current.detail?.score).toBeUndefined();
    failDetail = false;
    await flush(LIST_REFRESH_MS);

    expect(result.current.detail?.score).toBe(70);
  });

  it("recovers a pane whose first read failed", async () => {
    const app = queue();
    let failDetail = true;
    const base = morningApi(app.fetcher);
    const api = { ...base, get: (ref: number) => (failDetail ? Promise.reject(new Error("down")) : base.get(ref)) };
    const { result } = await picked(app, 42, api);
    expect(result.current.detailError).not.toBeNull();

    failDetail = false;
    await flush(LIST_REFRESH_MS);

    expect(result.current.detail?.display_no).toBe(42);
    expect(result.current.detailError).toBeNull();
  });

  it("drops a quiet answer for an earlier pick", async () => {
    const app = queue();
    const gate = deferred<void>();
    const { result } = await picked(app, 42);

    change(app, 42, { score: 70, score_band: "mid" });
    app.detailGates.set(42, gate);
    await flush(LIST_REFRESH_MS);
    act(() => result.current.select(41));
    await flush();
    await act(async () => {
      gate.resolve();
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.detail?.display_no).toBe(41);
  });

  it("drops a quiet answer that a Retry of the same Offer overtook", async () => {
    const app = queue();
    const gate = deferred<void>();
    const { result } = await picked(app, 42);

    change(app, 42, { score: 70, score_band: "mid" });
    app.detailGates.set(42, gate);
    await flush(LIST_REFRESH_MS); // the quiet read waits
    app.detailGates.delete(42);
    change(app, 42, { score: 75 });
    act(() => result.current.reloadDetail());
    await flush();
    expect(result.current.detail?.score).toBe(75);
    change(app, 42, { score: 70 });
    await act(async () => {
      gate.resolve();
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.detail?.score).toBe(75);
  });
});

describe("the dream flag against background reads", () => {
  function gatedSave(app: FakeApp) {
    const save = deferred<void>();
    const base = morningApi(app.fetcher);
    const api: MorningApi = {
      ...base,
      setDream: (ref, isDream) => save.promise.then(() => base.setDream(ref, isDream)),
    };
    return { api, save };
  }

  it("keeps a settled flag over a list read sent before the save settled", async () => {
    const app = queue();
    const gate = deferred<void>();
    const base = morningApi(app.fetcher);
    let reads = 0;
    const api = { ...base, list: () => ((reads += 1), reads === 2 ? base.list().then(async (rows) => (await gate.promise, rows)) : base.list()) };
    const { result } = await mounted(api);
    act(() => result.current.select(42));
    await flush();

    await flush(LIST_REFRESH_MS); // read #2 has its (old) answer, and waits
    act(() => result.current.toggleDream());
    await flush(); // the save settles: a dream
    await act(async () => {
      gate.resolve();
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.offers?.find((row) => row.display_no === 42)?.is_dream).toBe(true);
  });

  it("keeps an in-flight flag in the pane on a quiet read", async () => {
    const app = queue();
    const { api, save } = gatedSave(app);
    const { result } = await mounted(api);
    act(() => result.current.select(42));
    await flush();

    act(() => result.current.toggleDream());
    app.offers = app.offers.map((row) => (row.display_no === 42 ? { ...row, score: 70, score_band: "mid" } : row));
    await flush(LIST_REFRESH_MS);

    expect(result.current.detail?.score).toBe(70);
    expect(result.current.detail?.is_dream).toBe(true);
    save.resolve();
  });

  it("gives the flag back to the server after a failed save", async () => {
    const app = queue();
    app.failDream = true;
    const { result } = await mounted(morningApi(app.fetcher));
    act(() => result.current.select(42));
    await flush();

    act(() => result.current.toggleDream());
    await flush();
    app.offers = app.offers.map((row) => (row.display_no === 42 ? { ...row, is_dream: true } : row));
    await flush(LIST_REFRESH_MS);

    expect(result.current.offers?.find((row) => row.display_no === 42)?.is_dream).toBe(true);
  });

  it("gives the flag back to the server after a successful save", async () => {
    const app = queue();
    const { result } = await mounted(morningApi(app.fetcher));
    act(() => result.current.select(42));
    await flush();

    act(() => result.current.toggleDream());
    await flush();
    app.offers = app.offers.map((row) => (row.display_no === 42 ? { ...row, is_dream: false } : row));
    await flush(LIST_REFRESH_MS);

    expect(result.current.offers?.find((row) => row.display_no === 42)?.is_dream).toBe(false);
  });
});

describe("a late Watcher answer", () => {
  it("never puts an older last run back", async () => {
    const app = queue();
    const base = morningApi(app.fetcher);
    const slow = deferred<WatcherState>();
    let reads = 0;
    const api = { ...base, watcher: () => ((reads += 1), reads === 2 ? slow.promise : base.watcher()) };
    const { result } = await mounted(api);

    await flush(LIST_REFRESH_MS); // the background Watcher read waits
    act(() => result.current.runNow());
    await flush();
    expect(result.current.lastRun).toBe("2026-09-25T16:00:05Z");
    await act(async () => {
      slow.resolve({ source_state: "ok", last_run: null } as WatcherState);
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(result.current.lastRun).toBe("2026-09-25T16:00:05Z");
  });
});

describe("in the app", () => {
  function renderApp(app: FakeApp) {
    osColourScheme(false);
    return render(
      <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
    );
  }

  it("shows a new Offer in the rail without a toast or a status line", async () => {
    vi.useFakeTimers();
    const app = queue();
    renderApp(app);
    await flush();

    app.offers = [...app.offers, offer(43, { score: 80, score_band: "high" })];
    await flush(LIST_REFRESH_MS);

    const list = screen.getByRole("listbox", { name: "Offers" });
    expect(within(list).getAllByRole("option").map((row) => row.id)).toEqual(["offer-41", "offer-42", "offer-43"]);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(WATCHER_RUNNING)).toBeNull();
    expect(screen.queryByText(WATCHER_FINISHED)).toBeNull();
  });

  it("keeps the active row on its Offer when a re-read re-orders the queue", async () => {
    vi.useFakeTimers();
    const app = queue();
    renderApp(app);
    await flush();
    const list = screen.getByRole("listbox", { name: "Offers" });
    const rows = within(list).getAllByRole("option");
    await act(async () => {
      (rows[0] as HTMLElement).click(); // select #41
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      (rows[0] as HTMLElement).focus();
      list.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(document.activeElement?.id).toBe("offer-42");

    app.offers = [offer(40, { score: 99, score_band: "high" }), ...app.offers];
    await flush(LIST_REFRESH_MS);
    await act(async () => {
      list.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(document.activeElement?.id).toBe("offer-41");
  });
});
