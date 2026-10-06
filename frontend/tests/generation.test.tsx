/**
 * Story 3.7B: the generation panel in the Offer pane. It starts a job only on its button,
 * follows the job's server-sent events (deduplicated by `seq`), reads the job once at the end,
 * and picks a job in flight or finished back up from the Offer detail's `job`.
 */
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { ApiRequestError, COST_CAP_EXCEEDED, onCostCapRefusal } from "../src/api/http";
import {
  type EventSourceLike,
  type GenerationApi,
  generatePath,
  generationApi,
  isOfferJob,
  type JobEvent,
  jobEventsPath,
  packagePath,
  type JobStarted,
  type JobView,
  type OfferJob,
  parseJobEvent,
  readJob,
  SERVER_GENERATION,
  startGeneration,
} from "../src/api/jobs";
import { type OfferDetail as Offer, readOffer } from "../src/api/offers";
import { OfferDetail } from "../src/components/OfferDetail";
import { morningApi } from "../src/offers/useMorningList";
import { ToastProvider } from "../src/toast/ToastProvider";
import { fakeApp, offer } from "./morning-support";
import { deferred, fakeSettings, greenOnboarding, osColourScheme } from "./support";

const JOB_ID = "01900000-0000-7000-8000-00000000a001";
const PANEL = "Package";
const PAGE = "/offers/5/package";

class FakeStream implements EventSourceLike {
  readyState = 1;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  closed = false;
  private readonly listeners = new Map<string, (() => void)[]>();

  constructor(readonly url: string) {}

  addEventListener(type: string, listener: () => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  emit(...events: JobEvent[]): void {
    for (const event of events) {
      act(() => this.onmessage?.({ data: JSON.stringify(event), lastEventId: String(event.seq) } as MessageEvent));
    }
  }

  raw(data: unknown): void {
    act(() => this.onmessage?.({ data } as MessageEvent));
  }

  end(): void {
    act(() => {
      for (const listener of this.listeners.get("end") ?? []) listener();
    });
  }

  /** The connection dropped: `closed` when the browser gave up, else it reconnects. */
  drop(closed: boolean): void {
    this.readyState = closed ? 2 : 0;
    act(() => this.onerror?.(new Event("error")));
  }
}

function event(seq: number, annotation: string, status: JobEvent["status"] = "running"): JobEvent {
  const second = String(seq % 60).padStart(2, "0");
  return { seq, stage: "adapt", status, annotation, at: `2026-09-30T08:00:${second}.000Z` };
}

const EVENTS = [
  event(1, "Adapting CV for Offer #5"),
  event(2, "Attempt 1 of 3"),
  event(3, "Attempt 2 of 3: tone check failed"),
];

const SUMMARY = { cache_hit: false, tone_flags: 0, keyword_flags: 0, answers: 0, answer_flags: 0, answers_unchecked: 0, answers_drafted: 0, answers_kept: 0, answer_flags_new: 0, cost_capped: false, adapt_rejected: false };

function view(changes: Partial<JobView> = {}): JobView {
  return {
    job_id: JOB_ID,
    offer_id: "01900000-0000-7000-8000-000000000005",
    display_no: 5,
    url: PAGE,
    status: "finished",
    result: "ok",
    reason: null,
    force: false,
    scope: "full",
    summary: SUMMARY,
    created_at: "2026-09-30T08:00:00.000Z",
    finished_at: "2026-09-30T08:01:00.000Z",
    events: EVENTS,
    ...changes,
  };
}

interface FakeGeneration extends GenerationApi {
  streams: FakeStream[];
  started: [number, boolean][];
  reads: string[];
  startAnswer: () => Promise<JobStarted>;
  readAnswer: () => Promise<JobView>;
}

function fakeGeneration(): FakeGeneration {
  const api: FakeGeneration = {
    streams: [],
    started: [],
    reads: [],
    startAnswer: () =>
      Promise.resolve({ job_id: JOB_ID, created: true, display_no: 5, force_ignored: false, scope: "full" }),
    readAnswer: () => Promise.resolve(view()),
    start: (ref, force) => {
      api.started.push([ref, force]);
      return api.startAnswer();
    },
    read: (jobId) => {
      api.reads.push(jobId);
      return api.readAnswer();
    },
    follow: (jobId) => {
      const stream = new FakeStream(jobEventsPath(jobId));
      api.streams.push(stream);
      return stream;
    },
  };
  return api;
}

function hydrated(job: OfferJob | null = null, changes: Partial<Offer> = {}): Offer {
  return offer(5, { hydration: "pasted", job, ...changes });
}

function renderDetail(detail: Offer, api: GenerationApi) {
  return render(
    <ToastProvider>
      <OfferDetail
        offer={detail}
        error={null}
        dreamError={null}
        onToggleDream={() => undefined}
        onReload={() => undefined}
        hydrating={false}
        hydrateError={null}
        onHydrate={() => undefined}
        generation={api}
      />
    </ToastProvider>,
  );
}

function panel(): HTMLElement {
  return screen.getByRole("region", { name: PANEL });
}

function lastStream(api: FakeGeneration): FakeStream {
  const stream = api.streams.at(-1);
  if (stream === undefined) throw new Error("no stream was opened");
  return stream;
}

function liveRegions(): Element[] {
  return [...document.querySelectorAll('[aria-live="polite"]')];
}

async function startJob(api: FakeGeneration): Promise<FakeStream> {
  renderDetail(hydrated(), api);
  await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));
  await waitFor(() => expect(api.streams).toHaveLength(1));
  return lastStream(api);
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the generation panel", () => {
  it("starts nothing on mount: idle, a ghost button, no request", () => {
    const api = fakeGeneration();
    renderDetail(hydrated(), api);

    expect(within(panel()).getByRole("button", { name: "Generate package" })).toBeEnabled();
    expect(api.started).toEqual([]);
    expect(api.streams).toEqual([]);
    expect(api.reads).toEqual([]);
    expect(liveRegions()).toHaveLength(1);
    expect(liveRegions()[0]).toHaveTextContent(/^$/);
  });

  it("starts on its button, shows static skeletons and one polite line per event, then the package", async () => {
    const api = fakeGeneration();
    api.readAnswer = () =>
      Promise.resolve(view({ summary: { ...SUMMARY, tone_flags: 2, keyword_flags: 1 } }));
    const stream = await startJob(api);

    expect(api.started).toEqual([[5, false]]);
    expect(stream.url).toBe(`/api/jobs/${JOB_ID}/events`);
    const region = panel();
    expect(within(region).getByTestId("generation-skeleton")).toHaveAttribute("aria-hidden", "true");
    expect(region.querySelectorAll("[data-skeleton-block]")).toHaveLength(3);
    expect(liveRegions()).toHaveLength(1);
    expect(liveRegions()[0]).toHaveTextContent("Generation queued.");

    stream.emit(EVENTS[0] as JobEvent);
    expect(liveRegions()[0]).toHaveTextContent("Adapting CV for Offer #5");
    stream.emit(EVENTS[1] as JobEvent, EVENTS[2] as JobEvent);
    expect(liveRegions()).toHaveLength(1);
    expect(liveRegions()[0]).toHaveTextContent("Attempt 2 of 3: tone check failed");
    const earlier = within(region).getByRole("list");
    expect(within(earlier).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Adapting CV for Offer #5",
      "Attempt 1 of 3",
    ]);
    expect(region.querySelector('[role="progressbar"], [role="status"]')).toBeNull();
    expect(region.innerHTML).not.toMatch(/animate-|spinner|HUMAN · IN · LOOP/);

    stream.end();
    const link = await within(region).findByRole("link", { name: "Open the package" });
    expect(link).toHaveAttribute("href", PAGE);
    expect(stream.closed).toBe(true);
    expect(api.reads).toEqual([JOB_ID]);
    expect(region).toHaveTextContent("2 tone flags · 1 keyword flag");
    expect(within(region).queryByTestId("generation-skeleton")).toBeNull();
    expect(within(region).getByRole("button", { name: "Generate again" })).toBeEnabled();
  });

  it("shows the drafted and flagged answers beside the CV flags", async () => {
    const api = fakeGeneration();
    api.readAnswer = () =>
      Promise.resolve(
        view({ summary: { ...SUMMARY, answers: 2, answer_flags: 1, answers_result: "ok" } }),
      );
    const stream = await startJob(api);

    stream.end();
    const region = panel();
    await within(region).findByRole("link", { name: "Open the package" });
    expect(region).toHaveTextContent("2 drafted answers · 1 flagged answer");
    expect(region.querySelector('[data-part="answers-note"]')).toBeNull();
  });

  it("keeps the package link and notes why the answers were not drafted", async () => {
    for (const [result, line] of [
      ["degraded", "Answers not drafted, held back: the cost cap is reached."],
      ["failed", "Answers not drafted: the drafter is down."],
    ] as const) {
      const api = fakeGeneration();
      const reason = result === "degraded" ? "the cost cap is reached" : "the drafter is down";
      api.readAnswer = () =>
        Promise.resolve(
          view({ summary: { ...SUMMARY, answers_result: result, answers_reason: reason } }),
        );
      const stream = await startJob(api);

      stream.end();
      const region = panel();
      expect(await within(region).findByRole("link", { name: "Open the package" })).toHaveAttribute(
        "href",
        PAGE,
      );
      expect(region.querySelector('[data-part="answers-note"]')).toHaveTextContent(line);
      cleanup();
    }
  });

  it("says the answers were drafted but not checked when the claim check was held back", async () => {
    const api = fakeGeneration();
    const summary = {
      ...SUMMARY,
      answers: 2,
      answers_unchecked: 2,
      answers_result: "degraded",
      answers_reason: "the cost cap is reached",
    } as const;
    api.readAnswer = () => Promise.resolve(view({ summary }));
    const stream = await startJob(api);

    stream.end();
    const region = panel();
    const note = await waitFor(() => {
      const found = region.querySelector('[data-part="answers-note"]');
      expect(found).not.toBeNull();
      return found;
    });
    expect(note).toHaveTextContent(
      "Answers drafted, not checked for invented claims: the cost cap is reached.",
    );
    expect(region).not.toHaveTextContent("Answers not drafted");
    expect(region).toHaveTextContent("2 drafted answers");
  });

  it("disables its button while the start is in flight", async () => {
    const api = fakeGeneration();
    const gate = deferred<JobStarted>();
    api.startAnswer = () => gate.promise;
    renderDetail(hydrated(), api);

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));
    expect(within(panel()).getByRole("button", { name: "Generate package" })).toBeDisabled();

    await act(async () => {
      gate.resolve({ job_id: JOB_ID, created: true, display_no: 5, force_ignored: false, scope: "full" });
      await gate.promise;
    });
    expect(api.streams).toHaveLength(1);
  });

  it("shows no flags line when the package carries none", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);
    stream.end();

    await within(panel()).findByRole("link", { name: "Open the package" });
    expect(panel().querySelector('[data-part="package-flags"]')).toBeNull();
  });

  it("follows a job running at reload, replaying its past annotations", async () => {
    const api = fakeGeneration();
    renderDetail(hydrated({ job_id: JOB_ID, status: "running", result: null, scope: "full" }), api);

    expect(api.started).toEqual([]);
    const stream = lastStream(api);
    expect(stream.url).toBe(`/api/jobs/${JOB_ID}/events`);
    expect(liveRegions()[0]).toHaveTextContent("Generation running.");
    stream.emit(...EVENTS);

    expect(liveRegions()[0]).toHaveTextContent("Attempt 2 of 3: tone check failed");
    expect(within(panel()).getAllByRole("listitem")).toHaveLength(2);
  });

  it("follows a queued job too", () => {
    const api = fakeGeneration();
    renderDetail(hydrated({ job_id: JOB_ID, status: "queued", scope: "full" }), api);

    expect(api.streams).toHaveLength(1);
    expect(liveRegions()[0]).toHaveTextContent("Generation queued.");
  });

  it("shows a job finished ok earlier: the link and its flags, no skeleton, no stream", async () => {
    const api = fakeGeneration();
    api.readAnswer = () =>
      Promise.resolve(view({ summary: { ...SUMMARY, cache_hit: true, tone_flags: 1 } }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);

    const link = await within(panel()).findByRole("link", { name: "Open the package" });
    expect(link).toHaveAttribute("href", PAGE);
    expect(panel()).toHaveTextContent("1 tone flag");
    expect(panel()).not.toHaveTextContent("keyword flag");
    expect(within(panel()).queryByTestId("generation-skeleton")).toBeNull();
    expect(api.streams).toEqual([]);
    expect(api.reads).toEqual([JOB_ID]);
    expect(api.started).toEqual([]);
  });

  it("ends degraded on a banner with the reason, whose retry starts a new job, not forced", async () => {
    const api = fakeGeneration();
    api.readAnswer = () =>
      Promise.resolve(view({ result: "degraded", reason: "the monthly cost cap is reached" }));
    const stream = await startJob(api);
    stream.emit(event(1, "Adapting CV for Offer #5"), event(2, "CV adaptation degraded", "degraded"));
    stream.end();

    const banner = await within(panel()).findByRole("alert");
    expect(banner).toHaveTextContent("Generation degraded: the monthly cost cap is reached.");
    expect(screen.getByRole("region", { name: "Fields the recruiter form expects" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2 })).toBeInTheDocument();

    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(api.started).toEqual([
      [5, false],
      [5, false],
    ]);
    await waitFor(() => expect(api.streams).toHaveLength(2));
  });

  it("ends failed on the banner alone, with its retry", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ result: "failed", reason: "RuntimeError" }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "failed", scope: "full" }), api);

    const banner = await within(panel()).findByRole("alert");
    expect(banner).toHaveTextContent("Generation failed: RuntimeError.");
    expect(within(panel()).queryByRole("link")).toBeNull();
    expect(within(panel()).queryByTestId("generation-skeleton")).toBeNull();
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(api.started).toEqual([[5, false]]);
  });

  it("names a missing reason", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ result: "failed", reason: null }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "failed", scope: "full" }), api);

    expect(await within(panel()).findByRole("alert")).toHaveTextContent(
      "Generation failed: no reason given.",
    );
  });

  it("shows a refused start in the banner and keeps its button", async () => {
    const api = fakeGeneration();
    api.startAnswer = () =>
      Promise.reject(
        new ApiRequestError("offer_not_scored", "Offer #5 has no Score yet; run offer score 5"),
      );
    renderDetail(hydrated(), api);

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));

    const banner = await within(panel()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Generation not started: Offer #5 has no Score yet; run offer score 5.",
    );
    expect(within(banner).queryByRole("button")).toBeNull();
    expect(within(panel()).getByRole("button", { name: "Generate package" })).toBeEnabled();
    expect(api.streams).toEqual([]);
  });

  it("adds no duplicate annotation when the dropped stream replays", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);
    stream.emit(EVENTS[0] as JobEvent, EVENTS[1] as JobEvent);

    stream.drop(false); // the browser reconnects with Last-Event-ID
    stream.emit(EVENTS[0] as JobEvent, EVENTS[1] as JobEvent, EVENTS[2] as JobEvent);

    expect(api.reads).toEqual([]);
    expect(api.streams).toHaveLength(1);
    expect(within(panel()).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Adapting CV for Offer #5",
      "Attempt 1 of 3",
    ]);
    expect(liveRegions()[0]).toHaveTextContent("Attempt 2 of 3: tone check failed");
  });

  it("ignores a message that is not an event", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);

    stream.raw("not json");
    stream.raw(JSON.stringify({ seq: 1 }));
    stream.raw(42);

    expect(liveRegions()[0]).toHaveTextContent("Generation queued.");
  });

  it("notes a start that joined a running job without forcing it", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);
    stream.end();
    await within(panel()).findByRole("link", { name: "Open the package" });
    api.startAnswer = () =>
      Promise.resolve({ job_id: JOB_ID, created: false, display_no: 5, force_ignored: true, scope: "full" });

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate again" }));

    expect(api.started.at(-1)).toEqual([5, true]);
    expect(
      await within(panel()).findByText(
        "A generation was already running: it is followed as it is, not forced.",
      ),
    ).toBeInTheDocument();
    expect(api.streams).toHaveLength(2);
  });

  it("says the request runs right after an overnight job it joined (story 9.4)", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);
    stream.end();
    await within(panel()).findByRole("link", { name: "Open the package" });
    api.startAnswer = () =>
      Promise.resolve({
        job_id: JOB_ID,
        created: false,
        display_no: 5,
        force_ignored: false,
        scope: "full",
        joined: true,
        queued_after: true,
      });

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate again" }));

    const notice = await within(panel()).findByText("Ta demande passera juste après la génération en cours.");
    expect(notice).toHaveAttribute("lang", "fr");
    expect(within(panel()).queryByText(/not forced/)).toBeNull();
  });

  it("reads the job once when the browser gives the stream up, and settles a finished job", async () => {
    const api = fakeGeneration();
    const stream = await startJob(api);

    stream.drop(true);

    expect(await within(panel()).findByRole("link", { name: "Open the package" })).toBeInTheDocument();
    expect(api.reads).toEqual([JOB_ID]);
  });

  it("offers to follow again when the stream closed before the job ended", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ status: "running", result: null }));
    const stream = await startJob(api);
    stream.emit(EVENTS[0] as JobEvent);

    stream.drop(true);

    const banner = await within(panel()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Generation not followed: the event stream closed before the job ended.",
    );
    await userEvent.click(within(banner).getByRole("button", { name: "Follow again" }));
    expect(api.streams).toHaveLength(2);
    expect(liveRegions()[0]).toHaveTextContent("Adapting CV for Offer #5");
    expect(api.started).toEqual([[5, false]]);
  });

  it("offers to follow again when the final read fails", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed"));
    const stream = await startJob(api);

    stream.end();

    expect(await within(panel()).findByRole("alert")).toHaveTextContent(
      "Generation not followed: the store failed.",
    );
  });

  it("offers to follow again when a finished job cannot be read, then follows it", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed"));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);

    const banner = await within(panel()).findByRole("alert");
    api.readAnswer = () => Promise.resolve(view());
    await userEvent.click(within(banner).getByRole("button", { name: "Follow again" }));
    const stream = lastStream(api);
    stream.emit(...EVENTS);
    stream.end();

    expect(await within(panel()).findByRole("link", { name: "Open the package" })).toBeInTheDocument();
  });

  it("resumes following when a read at the end still finds the job running", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ status: "running", result: null }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);

    await waitFor(() => expect(api.streams).toHaveLength(1));
    expect(within(panel()).getAllByRole("listitem")).toHaveLength(2);
  });

  it("closes the stream when the pane goes, and reads nothing it sends afterwards", () => {
    const api = fakeGeneration();
    const { unmount } = renderDetail(hydrated({ job_id: JOB_ID, status: "running", scope: "full" }), api);
    const stream = lastStream(api);

    unmount();
    expect(stream.closed).toBe(true);
    stream.end();
    stream.drop(true);

    expect(api.reads).toEqual([]);
  });

  it("keeps the package when a forced start is refused, the refusal beside it", async () => {
    const api = fakeGeneration();
    api.readAnswer = () =>
      Promise.resolve(view({ summary: { ...SUMMARY, tone_flags: 2 } }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);
    await within(panel()).findByRole("link", { name: "Open the package" });
    api.startAnswer = () => Promise.reject(new ApiRequestError("red_gate", "the local model is down"));

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate again" }));

    expect(await within(panel()).findByRole("alert")).toHaveTextContent(
      "Generation not started: the local model is down.",
    );
    expect(within(panel()).getByRole("link", { name: "Open the package" })).toHaveAttribute("href", PAGE);
    expect(panel()).toHaveTextContent("2 tone flags");
    expect(within(panel()).getByRole("button", { name: "Generate again" })).toBeEnabled();
    expect(api.started).toEqual([[5, true]]);
  });

  it("moves focus to its heading when the focused button goes", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ result: "failed", reason: "RuntimeError" }));
    const stream = await startJob(api);
    const heading = within(panel()).getByRole("heading", { level: 3, name: PANEL });
    expect(heading).toHaveFocus();
    expect(heading).toHaveAttribute("tabindex", "-1");

    stream.end();
    const banner = await within(panel()).findByRole("alert");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(api.streams).toHaveLength(2));
    expect(heading).toHaveFocus();

    api.readAnswer = () => Promise.resolve(view({ status: "running", result: null }));
    lastStream(api).drop(true);
    const lost = await within(panel()).findByRole("alert");
    await userEvent.click(within(lost).getByRole("button", { name: "Follow again" }));
    expect(api.streams).toHaveLength(3);
    expect(heading).toHaveFocus();
  });

  it("keeps one live region for its whole life, announcing the start and the end", async () => {
    const api = fakeGeneration();
    renderDetail(hydrated(), api);
    const region = liveRegions()[0];

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));
    await waitFor(() => expect(api.streams).toHaveLength(1));
    expect(liveRegions()).toEqual([region]);
    expect(region).toHaveTextContent("Generation queued.");
    lastStream(api).end();

    await within(panel()).findByRole("link", { name: "Open the package" });
    expect(liveRegions()).toEqual([region]);
    expect(region).toHaveTextContent("Package ready.");
  });

  it("says in its live region how a job ended degraded", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ result: "degraded", reason: "the cap is reached" }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "degraded", scope: "full" }), api);

    await within(panel()).findByRole("alert");
    expect(liveRegions()).toHaveLength(1);
    expect(liveRegions()[0]).toHaveTextContent("Generation degraded: the cap is reached.");
  });

  it("stops after 5 failed reconnections in a row, reads the job once, then offers to follow again", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ status: "running", result: null }));
    const stream = await startJob(api);

    for (let n = 0; n < 4; n += 1) stream.drop(false);
    stream.emit(EVENTS[0] as JobEvent); // an event resets the count
    for (let n = 0; n < 4; n += 1) stream.drop(false);
    expect(api.reads).toEqual([]);
    expect(stream.closed).toBe(false);

    stream.drop(false);

    expect(stream.closed).toBe(true);
    expect(api.reads).toEqual([JOB_ID]);
    const banner = await within(panel()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Generation not followed: the event stream keeps failing to reconnect.",
    );
    expect(within(panel()).getByRole("button", { name: "Generate package" })).toBeEnabled();
  });

  it("starts a new job from the lost state", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed"));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);
    await within(panel()).findByRole("alert");

    await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));

    expect(api.started).toEqual([[5, false]]);
    await waitFor(() => expect(api.streams).toHaveLength(1));
  });

  it("carries the force-ignored note through a lost stream", async () => {
    const api = fakeGeneration();
    api.startAnswer = () =>
      Promise.resolve({ job_id: JOB_ID, created: false, display_no: 5, force_ignored: true, scope: "full" });
    api.readAnswer = () => Promise.resolve(view({ status: "running", result: null }));
    const note = "A generation was already running: it is followed as it is, not forced.";
    const stream = await startJob(api);
    expect(within(panel()).getByText(note)).toBeInTheDocument();

    stream.drop(true);
    await userEvent.click(await within(panel()).findByRole("button", { name: "Follow again" }));
    expect(within(panel()).getByText(note)).toBeInTheDocument();
  });

  it("picks up a newer job for the Offer when a re-read brings one, while idle or ended", async () => {
    const api = fakeGeneration();
    const { rerender } = renderDetail(hydrated(), api);
    const again = (job: OfferJob) =>
      rerender(
        <ToastProvider>
          <OfferDetail
            offer={hydrated(job)}
            error={null}
            dreamError={null}
            onToggleDream={() => undefined}
            onReload={() => undefined}
            hydrating={false}
            hydrateError={null}
            onHydrate={() => undefined}
            generation={api}
          />
        </ToastProvider>,
      );

    again({ job_id: JOB_ID, status: "running", result: null, scope: "full" });
    expect(api.streams).toHaveLength(1);
    api.readAnswer = () => Promise.resolve(view({ result: "failed", reason: "RuntimeError" }));
    lastStream(api).end();
    await within(panel()).findByRole("alert");
    again({ job_id: JOB_ID, status: "finished", result: "failed", scope: "full" });
    expect(api.reads).toEqual([JOB_ID]);

    const other = "01900000-0000-7000-8000-00000000a002";
    api.readAnswer = () => Promise.resolve(view({ job_id: other }));
    again({ job_id: other, status: "finished", result: "ok", scope: "full" });

    expect(await within(panel()).findByRole("link", { name: "Open the package" })).toBeInTheDocument();
    expect(api.reads).toEqual([JOB_ID, other]);
    expect(api.started).toEqual([]);
  });

  it("links an absolute package URL by its path, and refuses any other link", async () => {
    const api = fakeGeneration();
    api.readAnswer = () => Promise.resolve(view({ url: "http://127.0.0.1:8000/offers/5/package" }));
    const first = renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);
    expect(await within(panel()).findByRole("link", { name: "Open the package" })).toHaveAttribute(
      "href",
      "/offers/5/package",
    );
    first.unmount();

    api.readAnswer = () => Promise.resolve(view({ url: "javascript:alert(1)//offers/5/package" }));
    renderDetail(hydrated({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), api);
    expect(await within(panel()).findByRole("alert")).toHaveTextContent(
      "Package not linked: the app answered a link that is not a package page.",
    );
    expect(within(panel()).queryByRole("link")).toBeNull();
    expect(liveRegions()[0]).toHaveTextContent("Package not linked");
  });

  it("is absent for a snippet-only Offer, which keeps its paste form", () => {
    const api = fakeGeneration();
    renderDetail(offer(5, { hydration: "snippet_only" }), api);

    expect(screen.queryByRole("region", { name: PANEL })).toBeNull();
    expect(screen.getByRole("button", { name: "Store the text" })).toBeInTheDocument();
  });

  it("is a region labelled by its heading, measured like every section", () => {
    renderDetail(hydrated(), fakeGeneration());

    const region = panel();
    expect(region.tagName).toBe("SECTION");
    expect(region).toHaveClass("max-w-[var(--spacing-measure)]");
    expect(within(region).getByRole("heading", { level: 3, name: PANEL })).toBeInTheDocument();
  });
});

describe("selecting an Offer in the app", () => {
  it("never starts a job", async () => {
    osColourScheme(false);
    const app = fakeApp([hydrated()]);
    const streams: string[] = [];
    const api = generationApi(app.fetcher, (url) => {
      streams.push(url);
      return new FakeStream(url);
    });
    render(
      <App
        onboarding={greenOnboarding()}
        settings={fakeSettings(null)}
        morning={morningApi(app.fetcher)}
        generation={api}
      />,
    );
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
    await userEvent.click(within(list).getAllByRole("option")[0] as HTMLElement);

    await screen.findByRole("region", { name: PANEL });
    expect(app.log).toContain("GET /api/offers/5");
    expect(app.log.filter((line) => line.includes("/generate") || line.includes("/api/jobs"))).toEqual([]);
    expect(streams).toEqual([]);

    // The same wiring does post, once the panel's button is pressed.
    await userEvent.click(within(panel()).getByRole("button", { name: "Generate package" }));
    await waitFor(() => expect(app.log).toContain("POST /api/offers/5/generate"));
  });
});

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function answering(status: number, body: unknown) {
  const sent: { input: string; init: RequestInit | undefined }[] = [];
  const fetcher = (input: string, init?: RequestInit) => {
    sent.push({ input, init });
    return Promise.resolve(json(status, body));
  };
  return { fetcher, sent };
}

const OK = { ok: true, error: null, meta: {} };

describe("the jobs client", () => {
  it("posts the start as the app, forced only when asked", async () => {
    const started = { job_id: JOB_ID, created: true, display_no: 5, force_ignored: false, scope: "full" };
    const { fetcher, sent } = answering(202, { ...OK, data: started });

    expect(await startGeneration(5, false, fetcher)).toEqual(started);
    await startGeneration(5, true, fetcher);

    expect(sent.map((request) => request.input)).toEqual([
      "/api/offers/5/generate",
      "/api/offers/5/generate?force=true",
    ]);
    expect(sent[0]?.init?.method).toBe("POST");
    expect(sent[0]?.init?.headers).toMatchObject({ "X-ProPulse-Client": "app" });
  });

  it("refuses an unreadable start and announces a cost cap refusal", async () => {
    await expect(startGeneration(5, false, answering(202, { ...OK, data: { job_id: 1 } }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
    const heard: string[] = [];
    const stop = onCostCapRefusal((error) => heard.push(error.code));
    const refusal = { ok: false, data: null, error: { code: COST_CAP_EXCEEDED, message: "cap" }, meta: {} };
    await expect(startGeneration(5, false, answering(503, refusal).fetcher)).rejects.toMatchObject({
      code: COST_CAP_EXCEEDED,
    });
    stop();
    expect(heard).toEqual([COST_CAP_EXCEEDED]);
  });

  it("reads a job, and refuses one it cannot read", async () => {
    const { fetcher, sent } = answering(200, { ...OK, data: view() });
    expect(await readJob(JOB_ID, fetcher)).toEqual(view());
    expect(sent[0]?.input).toBe(`/api/jobs/${JOB_ID}`);

    const broken = [
      { ...view(), status: "lost" },
      { ...view(), result: "maybe" },
      { ...view(), reason: 3 },
      { ...view(), summary: { ...SUMMARY, tone_flags: -1 } },
      { ...view(), events: [{ ...EVENTS[0], stage: "draft" }] },
      { ...view(), summary: { ...view().summary, answer_flags: -1 } },
      { ...view(), summary: { ...view().summary, answers: -1 } },
      { ...view(), summary: { ...view().summary, answers_result: "maybe" } },
      { ...view(), summary: { ...view().summary, answers_reason: 3 } },
      { ...view(), events: [{ ...EVENTS[0], seq: 0 }] },
      { ...view(), offer_id: 5 },
      { ...view(), display_no: 0 },
      { ...view(), force: "no" },
      { ...view(), created_at: null },
      { ...view(), finished_at: 1 },
    ];
    for (const data of broken) {
      await expect(readJob(JOB_ID, answering(200, { ...OK, data }).fetcher)).rejects.toMatchObject({
        code: "unreadable",
      });
    }
  });

  it("parses stream data into events, or nothing", () => {
    expect(parseJobEvent(JSON.stringify(EVENTS[0]))).toEqual(EVENTS[0]);
    const drafting = { ...EVENTS[0], stage: "answers" };
    expect(parseJobEvent(JSON.stringify(drafting))).toEqual(drafting);
    expect(parseJobEvent("{")).toBeNull();
    expect(parseJobEvent(JSON.stringify({ ...EVENTS[0], status: "done" }))).toBeNull();
    expect(parseJobEvent(undefined)).toBeNull();
  });

  it("checks an Offer detail's job", () => {
    expect(isOfferJob({ job_id: JOB_ID, status: "running", result: null, scope: "full" })).toBe(true);
    expect(isOfferJob({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" })).toBe(true);
    expect(isOfferJob({ job_id: JOB_ID, status: "queued", scope: "full" })).toBe(true);
    expect(isOfferJob({ job_id: JOB_ID, status: "paused", result: null, scope: "full" })).toBe(false);
    expect(isOfferJob({ job_id: JOB_ID, status: "finished", result: "fine", scope: "full" })).toBe(false);
    expect(isOfferJob(null)).toBe(false);
  });

  it("reads an Offer detail with its job, and refuses a malformed one", async () => {
    const job = { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" };
    const good = answering(200, { ...OK, data: hydrated(job as OfferJob) });
    expect((await readOffer(5, good.fetcher)).job).toEqual(job);
    const bad = answering(200, { ...OK, data: { ...hydrated(), job: { job_id: JOB_ID } } });
    await expect(readOffer(5, bad.fetcher)).rejects.toMatchObject({ code: "unreadable" });
  });

  it("refuses a start answer without its Offer's number", async () => {
    const data = { job_id: JOB_ID, created: true, force_ignored: false, scope: "full" };
    await expect(startGeneration(5, false, answering(202, { ...OK, data }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it("reduces a package URL to its page path, or refuses it", () => {
    expect(packagePath("/offers/5/package")).toBe("/offers/5/package");
    expect(packagePath("https://localhost:8000/offers/12/package?x=1#y")).toBe("/offers/12/package");
    expect(packagePath("javascript:alert(1)")).toBeNull();
    expect(packagePath("data:text/html,/offers/5/package")).toBeNull();
    expect(packagePath("/offers/five/package")).toBeNull();
    expect(packagePath("/api/offers/5/package")).toBeNull();
    expect(packagePath("http://[::1")).toBeNull();
  });

  it("builds its paths", () => {
    expect(generatePath(12, false)).toBe("/api/offers/12/generate");
    expect(generatePath(12, true)).toBe("/api/offers/12/generate?force=true");
    expect(jobEventsPath(JOB_ID)).toBe(`/api/jobs/${JOB_ID}/events`);
  });

  it("opens the stream through its factory, and the server's through EventSource", async () => {
    const opened: string[] = [];
    const api = generationApi(answering(200, { ...OK, data: view() }).fetcher, (url) => {
      opened.push(url);
      return new FakeStream(url);
    });
    api.follow(JOB_ID);
    expect(opened).toEqual([`/api/jobs/${JOB_ID}/events`]);
    expect(await api.read(JOB_ID)).toEqual(view());

    const sources: string[] = [];
    vi.stubGlobal(
      "EventSource",
      class {
        constructor(url: string) {
          sources.push(url);
        }
      },
    );
    const started = { job_id: JOB_ID, created: true, display_no: 5, force_ignored: false, scope: "full" };
    vi.stubGlobal("fetch", () => Promise.resolve(json(202, { ...OK, data: started })));
    SERVER_GENERATION.follow(JOB_ID);
    expect(sources).toEqual([`/api/jobs/${JOB_ID}/events`]);
    expect(await SERVER_GENERATION.start(5, false)).toEqual(started);
  });
});
