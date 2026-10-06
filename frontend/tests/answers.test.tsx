/**
 * Story 3.8B: the answers grid in the Offer pane. Each open question is a cell whose text is
 * edited in place, takes the edited treatment at once, and is saved by a 600 ms debounce that
 * is flushed on blur, on unmount (keepalive), on `pagehide`, on demand, and before the package
 * link navigates. Timers are fake; the server is a scripted fetcher.
 */
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { answersApi, type AnswersApi, type AnswerView } from "../src/api/answers";
import type { Fetcher } from "../src/api/http";
import type { GenerationApi, JobView, OfferJob } from "../src/api/jobs";
import type { OfferDetail as Offer } from "../src/api/offers";
import { flushAll } from "../src/answers/flush";
import { SAVE_DEBOUNCE_MS } from "../src/answers/useAnswerCell";
import { browserNavigation } from "../src/components/GenerationPanel";
import { OfferDetail } from "../src/components/OfferDetail";
import { OpenAnswersGrid } from "../src/components/OpenAnswersGrid";
import { morningApi, useMorningList } from "../src/offers/useMorningList";
import { ToastProvider } from "../src/toast/ToastProvider";
import { fakeApp, offer } from "./morning-support";
import { type Deferred, deferred } from "./support";

const COVER = "Cover letter / motivation";
const WHY = "Why this role";
const REGION = "Open-ended answers";
const JOB_ID = "01900000-0000-7000-8000-00000000a001";

function answer(field: string, changes: Partial<AnswerView> = {}): AnswerView {
  const text = changes.text ?? changes.draft ?? `Draft for ${field}.`;
  return {
    field,
    char_budget: field === COVER ? 2000 : 500,
    draft: `Draft for ${field}.`,
    edited: false,
    text,
    over_budget: false,
    tone_violations: [],
    language_mismatch: null,
    draft_changed: false,
    invented_claims: [],
    claim_check: "passed",
    asked: true,
    stale: false,
    question_changed: false,
    ...changes,
  };
}

interface Sent {
  method: string;
  field: string;
  text: string | null;
  keepalive: boolean;
  client: string | undefined;
}

interface AnswerServer {
  fetcher: Fetcher;
  api: AnswersApi;
  sent: Sent[];
  /** Each request waits for the next gate, when one is queued. */
  gates: Deferred<void>[];
  /** Each request answers 500 while set. */
  failing: boolean;
  /** Only requests of this method fail, when set. */
  failMethod: string | null;
  /** What a PUT answers, beyond the text and `edited`. */
  onPut: (field: string, text: string) => Partial<AnswerView>;
}

function answerServer(): AnswerServer {
  const server: AnswerServer = {
    fetcher: async () => new Response("{}"),
    api: answersApi(async () => new Response("{}")),
    sent: [],
    gates: [],
    failing: false,
    failMethod: null,
    onPut: () => ({}),
  };
  server.fetcher = async (input, init) => {
    const match = /^\/api\/offers\/5\/answers\/(.+)$/.exec(input);
    const field = decodeURIComponent(match?.[1] ?? "");
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as { text: string }) : null;
    server.sent.push({
      method,
      field,
      text: body?.text ?? null,
      keepalive: init?.keepalive === true,
      client: (init?.headers as Record<string, string> | undefined)?.["X-ProPulse-Client"],
    });
    const gate = server.gates.shift();
    if (gate !== undefined) await gate.promise;
    if (server.failing || server.failMethod === method) {
      return new Response(
        JSON.stringify({
          ok: false,
          data: null,
          error: { code: "store_unavailable", message: "the encrypted store failed" },
          meta: {},
        }),
        { status: 500 },
      );
    }
    const data =
      method === "PUT" && body !== null
        ? answer(field, {
            edited: true,
            text: body.text,
            over_budget: [...body.text].length > (field === COVER ? 2000 : 500),
            ...server.onPut(field, body.text),
          })
        : answer(field);
    return new Response(JSON.stringify({ ok: true, data, error: null, meta: {} }), { status: 200 });
  };
  server.api = answersApi(server.fetcher);
  return server;
}

function puts(server: AnswerServer): Sent[] {
  return server.sent.filter((sent) => sent.method === "PUT");
}

async function tick(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function grid(): HTMLElement {
  return screen.getByRole("region", { name: REGION });
}

function field(label: string): HTMLTextAreaElement {
  return within(grid()).getByRole("textbox", { name: new RegExp(`^${label}`) });
}

function cellOf(label: string): HTMLElement {
  const cell = field(label).closest<HTMLElement>("[data-part='answer-cell']");
  if (cell === null) throw new Error(`no cell for ${label}`);
  return cell;
}

function type(label: string, text: string): void {
  fireEvent.change(field(label), { target: { value: text } });
}

function renderGrid(
  server: AnswerServer,
  answers: AnswerView[] | null = [answer(COVER), answer(WHY)],
  targetLanguage: "en" | "fr" | null = "en",
) {
  const element = (list: AnswerView[] | null) => (
    <ToastProvider>
      <OpenAnswersGrid displayNo={5} answers={list} api={server.api} targetLanguage={targetLanguage} />
    </ToastProvider>
  );
  const rendered = render(element(answers));
  return { ...rendered, rerenderWith: (list: AnswerView[] | null) => rendered.rerender(element(list)) };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("the grid", () => {
  it("shows one cell per asked question, its count, and no edited treatment (two drafts)", () => {
    renderGrid(answerServer());

    const region = grid();
    expect(region).toHaveClass("max-w-[var(--spacing-measure)]");
    expect(within(region).getAllByRole("textbox")).toHaveLength(2);
    expect(field(COVER)).toHaveValue(`Draft for ${COVER}.`);
    expect(field(COVER)).toHaveClass("font-serif");
    expect(cellOf(COVER)).toHaveTextContent(`${[...`Draft for ${COVER}.`].length} / 2000`);
    expect(cellOf(WHY)).toHaveTextContent("24 / 500");
    for (const cell of region.querySelectorAll("[data-part='answer-cell']")) {
      expect(cell).not.toHaveAttribute("data-edited");
      expect(cell).toHaveClass("border-rule-faint");
    }
    expect(region).not.toHaveTextContent("edited by hand");
    expect(region.querySelector(".answers-grid")).not.toBeNull();
    expect(within(region).getByRole("button", { name: `Copy ${COVER}` })).toBeVisible();
  });

  it("renders nothing without drafts, and one line without an open question", () => {
    const server = answerServer();
    const { rerenderWith } = renderGrid(server, null);
    expect(screen.queryByRole("region", { name: REGION })).toBeNull();

    rerenderWith([]);
    expect(grid()).toHaveTextContent("The form is not expected to ask any open question.");
    expect(within(grid()).queryByRole("textbox")).toBeNull();
  });

  it("names the server's flags: tone, language, staleness, an edit made earlier", () => {
    renderGrid(answerServer(), [
      answer(COVER, {
        edited: true,
        text: "Mine.",
        tone_violations: [
          { rule: "banned_phrase", phrase: "passionate", detail: "" },
          { rule: "em_dash", phrase: "—", detail: "" },
        ],
        language_mismatch: "fr",
        stale: true,
      }),
      answer(WHY, { language_mismatch: "en", stale: true }),
    ], "fr");

    const cover = cellOf(COVER);
    expect(cover).toHaveAttribute("data-edited");
    expect(cover).toHaveClass("border-accent-signal");
    expect(within(cover).getByText("· edited by hand", { exact: false })).toHaveClass("italic", "text-accent-signal");
    expect(cover).toHaveTextContent("banned phrase: passionate");
    expect(cover).toHaveTextContent("em dash: —");
    expect(cover).toHaveTextContent("Written in French, not English");
    // An edit is the user's own text: the regenerate hint is never shown on it (story 9.2).
    expect(cover).not.toHaveTextContent("Rédigée pour une autre langue");
    expect(cellOf(WHY)).toHaveTextContent("Written in English, not French");
    expect(cellOf(WHY)).toHaveTextContent(
      "Rédigée pour une autre langue ou d'autres questions : régénérez les réponses.",
    );
  });

  it("quotes each invented claim of a shown draft in mono, and names an unchecked draft", () => {
    renderGrid(answerServer(), [
      answer(COVER, {
        claim_check: "flagged",
        invented_claims: [
          { text: "I ran AWS platforms.", reason: "no_source" },
          { text: "I led 40 engineers.", reason: "numbers_differ" },
        ],
      }),
      answer(WHY, { claim_check: null }),
    ]);

    const cover = cellOf(COVER);
    expect(cover).toHaveTextContent('Not in your CV: "I ran AWS platforms."');
    expect(cover).toHaveTextContent('Differs from your CV: "I led 40 engineers."');
    const quotes = cover.querySelectorAll("[data-part='claim-quote']");
    expect([...quotes].map((quote) => quote.textContent)).toEqual([
      '"I ran AWS platforms."',
      '"I led 40 engineers."',
    ]);
    expect(quotes[0]).toHaveClass("font-mono");
    expect(field(COVER).getAttribute("aria-describedby")?.split(" ")).toHaveLength(3);
    expect(cover).not.toHaveTextContent("Not checked for invented claims");
    expect(cellOf(WHY)).toHaveTextContent("Not checked for invented claims");
  });

  it("leads each invented claim by its reason", () => {
    renderGrid(answerServer(), [
      answer(COVER, {
        claim_check: "flagged",
        invented_claims: [
          { text: "One.", reason: "no_source" },
          { text: "Two.", reason: "unknown_source" },
          { text: "Three.", reason: "name_differs" },
          { text: "Four.", reason: "numbers_differ" },
          { text: "Five.", reason: "not_extracted" },
        ],
      }),
    ]);

    const lines = [...cellOf(COVER).querySelectorAll("[data-part='answer-flags'] li")].map(
      (line) => line.textContent,
    );
    expect(lines).toEqual([
      'Not in your CV: "One."',
      'Not in your CV: "Two."',
      'Not in your CV: "Three."',
      'Differs from your CV: "Four."',
      'Not read by the check: "Five."',
    ]);
  });

  it("shows no claim line on an edit, saved or being typed", () => {
    const flagged: Partial<AnswerView> = {
      claim_check: "flagged",
      invented_claims: [{ text: "I ran AWS platforms.", reason: "no_source" }],
    };
    renderGrid(answerServer(), [
      answer(COVER, { ...flagged, edited: true, text: "Mine.", claim_check: null, invented_claims: [] }),
      answer(WHY, flagged),
    ]);

    expect(cellOf(COVER)).not.toHaveTextContent("Not checked for invented claims");
    expect(cellOf(WHY)).toHaveTextContent("Not in your CV:");
    type(WHY, "My own words.");
    expect(cellOf(WHY)).not.toHaveTextContent("Not in your CV:");
  });

  it("names the other language when the Offer's is unknown", () => {
    renderGrid(answerServer(), [answer(WHY, { language_mismatch: "fr" })], null);
    expect(cellOf(WHY)).toHaveTextContent("Written in French, not English");
  });
});

describe("saving", () => {
  it("takes the edited treatment at once and puts once after 600 ms (type then pause)", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.onPut = () => ({ tone_violations: [{ rule: "banned_phrase", phrase: "dynamic", detail: "" }] });
    renderGrid(server);

    type(WHY, "A dynamic team.");
    expect(cellOf(WHY)).toHaveAttribute("data-edited");
    expect(cellOf(WHY)).toHaveTextContent("· edited by hand");
    await tick(SAVE_DEBOUNCE_MS - 1);
    expect(server.sent).toEqual([]);

    await tick(1);
    expect(puts(server)).toEqual([
      { method: "PUT", field: WHY, text: "A dynamic team.", keepalive: false, client: "app" },
    ]);
    expect(cellOf(WHY)).toHaveTextContent("banned phrase: dynamic");
    expect(cellOf(WHY)).toHaveAttribute("data-edited");
  });

  it("sends one put with the last text (type fast)", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(COVER, "O");
    await tick(200);
    type(COVER, "On");
    await tick(200);
    type(COVER, "One");
    await tick(SAVE_DEBOUNCE_MS);

    expect(puts(server).map((sent) => sent.text)).toEqual(["One"]);
  });

  it("states how far over budget the text is", async () => {
    vi.useFakeTimers();
    renderGrid(answerServer());

    type(COVER, "x".repeat(2100));
    expect(cellOf(COVER)).toHaveTextContent("2100 / 2000");
    expect(cellOf(COVER)).toHaveTextContent("Over by 100 characters (limit 2000)");
    type(WHY, "é".repeat(501));
    expect(cellOf(WHY)).toHaveTextContent("Over by 1 character (limit 500)");
  });

  it("never sends a blank text, and says the draft stays", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(WHY, "   ");
    await tick(SAVE_DEBOUNCE_MS);
    fireEvent.focusOut(field(WHY));
    await tick();

    expect(server.sent).toEqual([]);
    expect(cellOf(WHY)).toHaveTextContent("An empty answer is not saved; the draft stays");
  });

  it("keeps the local text on a failed save, and resends it on retry", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    renderGrid(server);

    type(WHY, "Mine.");
    await tick(SAVE_DEBOUNCE_MS);
    const banner = within(cellOf(WHY)).getByRole("alert");
    expect(banner).toHaveTextContent("Answer not saved: the encrypted store failed.");
    expect(field(WHY)).toHaveValue("Mine.");

    server.failing = false;
    fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await tick();
    expect(puts(server).map((sent) => sent.text)).toEqual(["Mine.", "Mine."]);
    expect(within(cellOf(WHY)).queryByRole("alert")).toBeNull();
    expect(field(WHY)).toHaveValue("Mine.");
  });

  it("keeps one request in flight per cell; the newer text is sent next", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const first = deferred<void>();
    server.gates.push(first);
    renderGrid(server);

    type(WHY, "First.");
    await tick(SAVE_DEBOUNCE_MS);
    type(WHY, "Second.");
    await tick(SAVE_DEBOUNCE_MS);
    expect(puts(server).map((sent) => sent.text)).toEqual(["First."]);

    first.resolve();
    await tick();
    expect(puts(server).map((sent) => sent.text)).toEqual(["First.", "Second."]);
    expect(field(WHY)).toHaveValue("Second.");
  });

  it("flushes at once when the text loses focus", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(COVER, "Mine.");
    fireEvent.focusOut(field(COVER));
    await tick();
    expect(puts(server).map((sent) => sent.text)).toEqual(["Mine."]);
    await tick(SAVE_DEBOUNCE_MS);
    expect(puts(server)).toHaveLength(1);
  });

  it("sends the pending edit with keepalive when the pane goes (leave pane)", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { unmount } = renderGrid(server);

    type(COVER, "Unsaved.");
    unmount();
    await tick();
    expect(puts(server)).toEqual([
      { method: "PUT", field: COVER, text: "Unsaved.", keepalive: true, client: "app" },
    ]);
    await tick(SAVE_DEBOUNCE_MS);
    expect(puts(server)).toHaveLength(1);
  });

  it("sends nothing on unmount without a pending edit", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { unmount } = renderGrid(server);
    unmount();
    await tick(SAVE_DEBOUNCE_MS);
    expect(server.sent).toEqual([]);
  });

  it("sends the pending edit with keepalive on pagehide", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(WHY, "Leaving.");
    window.dispatchEvent(new Event("pagehide"));
    await tick();
    expect(puts(server)).toEqual([
      { method: "PUT", field: WHY, text: "Leaving.", keepalive: true, client: "app" },
    ]);
  });

  it("sends every pending edit on flushAll, and resolves once they are saved", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(COVER, "One.");
    type(WHY, "Two.");
    let done = false;
    const all = flushAll().then(() => {
      done = true;
    });
    await tick();
    await all;
    expect(done).toBe(true);
    expect(puts(server).map((sent) => sent.field).sort()).toEqual([COVER, WHY]);
  });
});

describe("a draft generated again after an edit", () => {
  it("asks before it clears the edit, and shows the draft once cleared", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server, [answer(COVER, { edited: true, text: "Mine.", draft_changed: true })]);

    const cell = cellOf(COVER);
    expect(cell).toHaveTextContent("The draft was generated again after this text was edited.");
    fireEvent.click(within(cell).getByRole("button", { name: "Use the new draft" }));
    expect(cell).toHaveTextContent("Replace my text with the new draft?");
    fireEvent.click(within(cell).getByRole("button", { name: "Keep mine" }));
    expect(server.sent).toEqual([]);
    expect(field(COVER)).toHaveValue("Mine.");

    fireEvent.click(within(cell).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cell).getByRole("button", { name: "Replace" }));
    await tick();
    expect(server.sent.map((sent) => `${sent.method} ${sent.field}`)).toEqual([`DELETE ${COVER}`]);
    expect(field(COVER)).toHaveValue(`Draft for ${COVER}.`);
    expect(cellOf(COVER)).not.toHaveAttribute("data-edited");
    expect(cellOf(COVER)).not.toHaveTextContent("Use the new draft");
  });

  it("shows a failed clear as a banner that tries again", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    renderGrid(server, [answer(COVER, { edited: true, text: "Mine.", draft_changed: true })]);

    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Replace" }));
    await tick();
    const banner = within(cellOf(COVER)).getByRole("alert");
    expect(banner).toHaveTextContent("Answer not cleared: the encrypted store failed.");
    expect(field(COVER)).toHaveValue("Mine.");

    server.failing = false;
    fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await tick();
    expect(field(COVER)).toHaveValue(`Draft for ${COVER}.`);
    expect(within(cellOf(COVER)).queryByRole("alert")).toBeNull();
  });
});

describe("answers no longer asked", () => {
  it("lists them apart, uneditable, each deleted by its own button", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server, [
      answer(WHY),
      answer("Why us", { asked: false, edited: true, text: "Old text.", draft: null }),
    ]);

    const region = grid();
    const heading = within(region).getByRole("heading", { level: 4, name: "No longer asked" });
    const list = within(region).getByRole("list", { name: "No longer asked" });
    expect(heading).toBeInTheDocument();
    expect(list).toHaveTextContent("Old text.");
    expect(within(region).getAllByRole("textbox")).toHaveLength(1);

    fireEvent.click(within(list).getByRole("button", { name: "Delete my text for Why us" }));
    await tick();
    expect(server.sent.map((sent) => `${sent.method} ${sent.field}`)).toEqual(["DELETE Why us"]);
    expect(within(region).queryByRole("list", { name: "No longer asked" })).toBeNull();
  });

  it("keeps a retired answer whose delete failed, with a retry", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    renderGrid(server, [answer("Why us", { asked: false, edited: true, text: "Old.", draft: null })]);

    fireEvent.click(screen.getByRole("button", { name: "Delete my text for Why us" }));
    await tick();
    const banner = within(grid()).getByRole("alert");
    expect(banner).toHaveTextContent("Answer not cleared: the encrypted store failed.");

    server.failing = false;
    fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await tick();
    expect(grid()).toHaveTextContent("The form is not expected to ask any open question.");
  });
});

describe("copying", () => {
  it("copies label: text, the local text included, and shows the toast", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    renderGrid(answerServer());

    await user.click(within(grid()).getByRole("button", { name: `Copy ${WHY}` }));
    expect(write).toHaveBeenLastCalledWith(`${WHY}: Draft for ${WHY}.`);
    expect(await screen.findByText("Copied to clipboard")).toBeInTheDocument();
  });

  it("shows a refused copy as a banner in the cell that tries again", async () => {
    const user = userEvent.setup();
    const write = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockRejectedValueOnce(new Error("the document is not focused"));
    renderGrid(answerServer());

    await user.click(within(grid()).getByRole("button", { name: `Copy ${COVER}` }));
    const banner = await within(cellOf(COVER)).findByRole("alert");
    expect(banner).toHaveTextContent("Answer not copied: the document is not focused.");
    await user.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(within(cellOf(COVER)).queryByRole("alert")).toBeNull());
    expect(write).toHaveBeenCalledTimes(2);
  });
});

describe("freshness", () => {
  it("takes new drafts in untouched cells and keeps a pending edit (job finished)", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const gate = deferred<void>();
    server.gates.push(gate);
    const { rerenderWith } = renderGrid(server);

    type(WHY, "Mine, being saved.");
    await tick(SAVE_DEBOUNCE_MS);
    rerenderWith([
      answer(COVER, { draft: "New cover draft.", text: "New cover draft." }),
      answer(WHY, { draft: "New why draft.", text: "New why draft." }),
    ]);
    expect(field(COVER)).toHaveValue("New cover draft.");
    expect(field(WHY)).toHaveValue("Mine, being saved.");

    gate.resolve();
    await tick();
    expect(field(WHY)).toHaveValue("Mine, being saved.");
    expect(cellOf(WHY)).toHaveAttribute("data-edited");
  });

  it("keeps a text whose save failed over a new read", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    const { rerenderWith } = renderGrid(server);

    type(WHY, "Unsaved.");
    await tick(SAVE_DEBOUNCE_MS);
    rerenderWith([answer(COVER), answer(WHY, { text: "Newer draft.", draft: "Newer draft." })]);
    expect(field(WHY)).toHaveValue("Unsaved.");
  });

  it("reads the Offer again quietly, keeping the pane", async () => {
    vi.useFakeTimers();
    const app = fakeApp([offer(5, { hydration: "pasted", answers: [answer(WHY)] })]);
    const { result } = renderHook(() => useMorningList(morningApi(app.fetcher)));
    await tick();
    act(() => result.current.select(5));
    await tick();
    expect(result.current.detail?.answers).toHaveLength(1);

    app.offers = [offer(5, { hydration: "pasted", answers: [answer(WHY), answer(COVER)] })];
    const gate = deferred<void>();
    app.detailGates.set(5, gate);
    act(() => result.current.refreshDetail());
    await tick();
    expect(result.current.detail?.answers).toHaveLength(1);
    gate.resolve();
    await tick();
    expect(result.current.detail?.answers).toHaveLength(2);
    expect(app.log.filter((line) => line === "GET /api/offers/5")).toHaveLength(2);
  });

  it("reads nothing again without a selection", async () => {
    vi.useFakeTimers();
    const app = fakeApp([offer(5)]);
    const { result } = renderHook(() => useMorningList(morningApi(app.fetcher)));
    await tick();
    act(() => result.current.refreshDetail());
    await tick();
    expect(app.log.filter((line) => line.startsWith("GET /api/offers/"))).toEqual([]);
  });
});

// ------------------------------------------------------------------ the generation panel
const SUMMARY = { cache_hit: false, tone_flags: 0, keyword_flags: 0, answers: 2, answer_flags: 0, answers_unchecked: 0, answers_drafted: 0, answers_kept: 0, answer_flags_new: 0, cost_capped: false, adapt_rejected: false };

function jobView(): JobView {
  return {
    job_id: JOB_ID,
    offer_id: "01900000-0000-7000-8000-000000000005",
    display_no: 5,
    url: "/offers/5/package",
    status: "finished",
    result: "ok",
    reason: null,
    force: false,
    scope: "full",
    summary: SUMMARY,
    created_at: "2026-09-30T08:00:00.000Z",
    finished_at: "2026-09-30T08:01:00.000Z",
    events: [],
  };
}

interface Stream {
  readyState: number;
  onmessage: ((event: MessageEvent) => void) | null;
  onerror: ((event: Event) => void) | null;
  end: () => void;
  addEventListener: (type: string, listener: () => void) => void;
  close: () => void;
}

function generation(
  read: () => Promise<JobView> = () => Promise.resolve(jobView()),
): GenerationApi & { streams: Stream[] } {
  const streams: Stream[] = [];
  return {
    streams,
    start: () => Promise.resolve({ job_id: JOB_ID, created: true, display_no: 5, force_ignored: false, scope: "full" }),
    read: () => read(),
    follow: () => {
      const listeners: (() => void)[] = [];
      const stream: Stream = {
        readyState: 1,
        onmessage: null,
        onerror: null,
        addEventListener: (_type, listener) => listeners.push(listener),
        close: () => {
          stream.readyState = 2;
        },
        end: () => {
          for (const listener of listeners) listener();
        },
      };
      streams.push(stream);
      return stream;
    },
  };
}

function detail(job: OfferJob | null, answers: AnswerView[] = [answer(WHY)]): Offer {
  return offer(5, { hydration: "pasted", job, answers, target_language: "en" });
}

function renderDetail(
  shown: Offer,
  api: GenerationApi,
  server: AnswerServer,
  navigate: (path: string) => void,
  onGenerated?: () => void,
) {
  return render(
    <ToastProvider>
      <OfferDetail
        offer={shown}
        error={null}
        dreamError={null}
        onToggleDream={() => undefined}
        onReload={() => undefined}
        hydrating={false}
        hydrateError={null}
        onHydrate={() => undefined}
        generation={api}
        answers={server.api}
        navigate={navigate}
        {...(onGenerated === undefined ? {} : { onGenerated })}
      />
    </ToastProvider>,
  );
}

describe("the pane", () => {
  it("places the grid after the generation panel, for a hydrated Offer only", async () => {
    const server = answerServer();
    const { rerender } = renderDetail(detail(null), generation(), server, () => undefined);
    const panel = screen.getByRole("region", { name: "Package" });
    expect(panel.compareDocumentPosition(grid()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    rerender(
      <ToastProvider>
        <OfferDetail
          offer={offer(5, { answers: [answer(WHY)] })}
          error={null}
          dreamError={null}
          onToggleDream={() => undefined}
          onReload={() => undefined}
          hydrating={false}
          hydrateError={null}
          onHydrate={() => undefined}
        />
      </ToastProvider>,
    );
    expect(screen.queryByRole("region", { name: REGION })).toBeNull();
  });

  it("waits for the pending save before following the package link", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const gate = deferred<void>();
    server.gates.push(gate);
    const navigate = vi.fn();
    renderDetail(detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), generation(), server, navigate);
    await tick();

    type(WHY, "Last words.");
    fireEvent.click(screen.getByRole("link", { name: "Open the package" }));
    await tick();
    expect(puts(server).map((sent) => sent.text)).toEqual(["Last words."]);
    expect(navigate).not.toHaveBeenCalled();

    gate.resolve();
    await tick();
    expect(navigate).toHaveBeenCalledWith("/offers/5/package");
  });

  it("still follows the link when the save fails, the banner kept", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    const navigate = vi.fn();
    renderDetail(detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), generation(), server, navigate);
    await tick();

    type(WHY, "Last words.");
    fireEvent.click(screen.getByRole("link", { name: "Open the package" }));
    await tick();
    expect(navigate).toHaveBeenCalledWith("/offers/5/package");
    expect(within(cellOf(WHY)).getByRole("alert")).toHaveTextContent("Answer not saved");
  });

  it("leaves a click that opens another tab to the browser, the edits sent alongside", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const navigate = vi.fn();
    renderDetail(detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), generation(), server, navigate);
    await tick();

    type(WHY, "Aside.");
    const link = screen.getByRole("link", { name: "Open the package" });
    let prevented: boolean | null = null;
    const record = (event: MouseEvent): void => {
      prevented = event.defaultPrevented;
      event.preventDefault(); // jsdom does not open tabs
    };
    document.addEventListener("click", record);
    fireEvent.click(link, { ctrlKey: true });
    document.removeEventListener("click", record);
    await tick();
    expect(prevented).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(puts(server).map((sent) => sent.text)).toEqual(["Aside."]);
  });

  it("asks for a re-read once a followed job ends, not for a job read at once", async () => {
    vi.useFakeTimers();
    const onGenerated = vi.fn();
    const api = generation();
    const server = answerServer();
    const { unmount } = renderDetail(
      detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }),
      api,
      server,
      () => undefined,
      onGenerated,
    );
    await tick();
    expect(onGenerated).not.toHaveBeenCalled();
    unmount();

    renderDetail(detail({ job_id: JOB_ID, status: "running", scope: "full" }), api, server, () => undefined, onGenerated);
    await tick();
    act(() => api.streams.at(-1)?.end());
    await tick();
    expect(onGenerated).toHaveBeenCalledTimes(1);
  });

  it("navigates with the browser by default", async () => {
    vi.useFakeTimers();
    const assign = vi.spyOn(browserNavigation, "assign").mockImplementation(() => undefined);
    render(
      <ToastProvider>
        <OfferDetail
          offer={detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" })}
          error={null}
          dreamError={null}
          onToggleDream={() => undefined}
          onReload={() => undefined}
          hydrating={false}
          hydrateError={null}
          onHydrate={() => undefined}
          generation={generation()}
          answers={answerServer().api}
        />
      </ToastProvider>,
    );
    await tick();
    fireEvent.click(screen.getByRole("link", { name: "Open the package" }));
    await tick();
    expect(assign).toHaveBeenCalledWith("/offers/5/package");
  });
});

describe("the app", () => {
  it("reads the Offer again when its job ends", async () => {
    const { App } = await import("../src/App");
    const { fakeSettings, greenOnboarding, osColourScheme } = await import("./support");
    osColourScheme(false);
    const app = fakeApp([
      offer(5, { hydration: "pasted", score: 90, score_band: "high", answers: null, job: null }),
    ]);
    const api = generation();
    const user = userEvent.setup();
    render(
      <App
        onboarding={greenOnboarding()}
        settings={fakeSettings(null)}
        morning={morningApi(app.fetcher)}
        generation={api}
      />,
    );
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await user.click(await within(list).findByRole("option"));
    await user.click(await screen.findByRole("button", { name: "Generate package" }));
    await waitFor(() => expect(api.streams).toHaveLength(1));

    app.offers = [
      offer(5, {
        hydration: "pasted",
        score: 90,
        score_band: "high",
        answers: [answer(WHY)],
        job: { job_id: JOB_ID, status: "finished", result: "ok", scope: "full" },
      }),
    ];
    act(() => api.streams[0]?.end());
    // The Brief keeps the answers section in place before any draft; the re-read fills it.
    await waitFor(() =>
      expect(within(screen.getByRole("region", { name: REGION })).getByRole("textbox", { name: WHY })).toBeInTheDocument(),
    );
    expect(app.log.filter((line) => line === "GET /api/offers/5")).toHaveLength(2);
  });
});

describe("pending state", () => {
  it("restores a pending edit when the clear fails, and saves it", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failMethod = "DELETE";
    renderGrid(server, [answer(COVER, { edited: true, text: "Mine.", draft_changed: true })]);

    type(COVER, "Mine, amended.");
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Replace" }));
    await tick();
    expect(within(cellOf(COVER)).getByRole("alert")).toHaveTextContent("Answer not cleared");
    await tick(SAVE_DEBOUNCE_MS);
    expect(puts(server).map((sent) => sent.text)).toEqual(["Mine, amended."]);
  });

  it("sends one clear while one is running, however often Retry is pressed", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failMethod = "DELETE";
    renderGrid(server, [answer(COVER, { edited: true, text: "Mine.", draft_changed: true })]);
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Replace" }));
    await tick();

    server.failMethod = null;
    const gate = deferred<void>();
    server.gates.push(gate);
    const retry = within(within(cellOf(COVER)).getByRole("alert")).getByRole("button", { name: "Retry" });
    fireEvent.click(retry);
    fireEvent.click(retry);
    await tick();
    expect(server.sent.filter((sent) => sent.method === "DELETE")).toHaveLength(2);
    gate.resolve();
    await tick();
    expect(field(COVER)).toHaveValue(`Draft for ${COVER}.`);
  });

  it("keeps a newer view aside while pending, and takes it once nothing is pending", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { rerenderWith } = renderGrid(server);

    type(WHY, "Typing.");
    rerenderWith([answer(COVER), answer(WHY, { draft: "New draft.", text: "New draft." })]);
    expect(field(WHY)).toHaveValue("Typing.");
    type(WHY, `Draft for ${WHY}.`);
    await tick(SAVE_DEBOUNCE_MS);

    expect(server.sent).toEqual([]);
    expect(field(WHY)).toHaveValue("New draft.");
  });

  it("drops a view kept aside once a save answers a newer one", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { rerenderWith } = renderGrid(server);

    type(WHY, "Mine.");
    rerenderWith([answer(COVER), answer(WHY, { draft: "Older read.", text: "Older read." })]);
    await tick(SAVE_DEBOUNCE_MS);
    expect(field(WHY)).toHaveValue("Mine.");
  });

  it("puts nothing when the text is typed back to the one loaded", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    renderGrid(server);

    type(WHY, "Other.");
    type(WHY, `Draft for ${WHY}.`);
    await tick(SAVE_DEBOUNCE_MS);
    expect(server.sent).toEqual([]);
    expect(cellOf(WHY)).not.toHaveAttribute("data-edited");
  });

  it("adopts the text as the server saved it, and takes later views", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.onPut = (_, text) => ({ text: text.trim() });
    const { rerenderWith } = renderGrid(server);

    type(WHY, "Mine.   ");
    await tick(SAVE_DEBOUNCE_MS);
    expect(field(WHY)).toHaveValue("Mine.");

    rerenderWith([answer(COVER), answer(WHY, { edited: true, text: "Mine.", draft_changed: true })]);
    expect(cellOf(WHY)).toHaveTextContent("Use the new draft");
  });

  it("leaves nothing pending on a blank text: a new view is taken", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { rerenderWith } = renderGrid(server);

    type(WHY, "  ");
    await tick(SAVE_DEBOUNCE_MS);
    rerenderWith([answer(COVER), answer(WHY, { draft: "New draft.", text: "New draft." })]);
    expect(field(WHY)).toHaveValue("New draft.");
    expect(server.sent).toEqual([]);
  });

  it("clears a save error on a blank text; Retry sends nothing", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    renderGrid(server);

    type(WHY, "Mine.");
    await tick(SAVE_DEBOUNCE_MS);
    const retry = within(within(cellOf(WHY)).getByRole("alert")).getByRole("button", { name: "Retry" });
    type(WHY, " ");
    fireEvent.click(retry);
    await tick();
    expect(puts(server)).toHaveLength(1);
    expect(within(cellOf(WHY)).queryByRole("alert")).toBeNull();
  });

  it("says which text stays under a blank one", () => {
    renderGrid(answerServer(), [answer(COVER, { edited: true, text: "Mine." }), answer(WHY)]);
    type(COVER, "");
    type(WHY, "");
    expect(cellOf(COVER)).toHaveTextContent("An empty answer is not saved; the text stored earlier stays");
    expect(cellOf(WHY)).toHaveTextContent("An empty answer is not saved; the draft stays");
  });

  it("sends nothing on unmount for a blank text", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const { unmount } = renderGrid(server);
    type(WHY, " ");
    unmount();
    await tick(SAVE_DEBOUNCE_MS);
    expect(server.sent).toEqual([]);
  });
});

describe("keepalive, limits and announcements", () => {
  it("keeps keepalive bodies under 60 KiB in total on pagehide, the rest sent without it", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const gate = deferred<void>();
    server.gates.push(gate);
    renderGrid(server);

    type(COVER, "é".repeat(20_000));
    type(WHY, "é".repeat(20_000));
    window.dispatchEvent(new Event("pagehide"));
    await tick();
    expect(puts(server).map((sent) => sent.keepalive)).toEqual([true, false]);
    gate.resolve();
    await tick();
  });

  it("removes its pagehide listener when it goes", () => {
    const remove = vi.spyOn(window, "removeEventListener");
    const { unmount } = renderGrid(answerServer());
    unmount();
    expect(remove.mock.calls.some(([name]) => name === "pagehide")).toBe(true);
  });

  it("cuts a paste to the limit in code points, and says so", () => {
    renderGrid(answerServer());
    type(COVER, "\u{1F600}".repeat(20_001));
    expect([...field(COVER).value]).toHaveLength(20_000);
    expect(field(COVER)).not.toHaveAttribute("maxlength");
    expect(cellOf(COVER)).toHaveTextContent("Text cut to 20000 characters, the most an answer holds.");
    type(COVER, "Short.");
    expect(cellOf(COVER)).not.toHaveTextContent("Text cut");
  });

  it("announces the save, and describes the text with its flags", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const gate = deferred<void>();
    server.gates.push(gate);
    const error = vi.spyOn(console, "error");
    renderGrid(server, [
      answer(WHY, {
        tone_violations: [
          { rule: "banned_phrase", phrase: "passionate", detail: "" },
          { rule: "banned_phrase", phrase: "passionate", detail: "" },
        ],
      }),
    ]);
    expect(field(WHY)).toHaveAccessibleDescription(
      "24 / 500 banned phrase: passionate banned phrase: passionate",
    );
    expect(within(cellOf(WHY)).getAllByText("banned phrase: passionate")).toHaveLength(2);

    type(WHY, "x".repeat(501));
    const status = cellOf(WHY).querySelector("[aria-live='polite']");
    await tick(SAVE_DEBOUNCE_MS);
    expect(status).toHaveTextContent("Saving…");
    expect(field(WHY)).toHaveAccessibleDescription(/Over by 1 character/);
    gate.resolve();
    await tick();
    expect(status).toHaveTextContent("Saved");
    expect(error).not.toHaveBeenCalled();
  });
});

describe("focus", () => {
  it("returns to the text after Replace or Keep mine", async () => {
    vi.useFakeTimers();
    renderGrid(answerServer(), [answer(COVER, { edited: true, text: "Mine.", draft_changed: true })]);

    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Keep mine" }));
    expect(field(COVER)).toHaveFocus();

    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Use the new draft" }));
    fireEvent.click(within(cellOf(COVER)).getByRole("button", { name: "Replace" }));
    expect(field(COVER)).toHaveFocus();
    await tick();
  });

  it("moves to the grid heading after Delete my text", async () => {
    vi.useFakeTimers();
    renderGrid(answerServer(), [answer(WHY), answer("Why us", { asked: false, edited: true, text: "Old." })]);
    fireEvent.click(screen.getByRole("button", { name: "Delete my text for Why us" }));
    await tick();
    expect(within(grid()).getByRole("heading", { level: 3, name: REGION })).toHaveFocus();
  });
});

describe("retired answers, again", () => {
  it("shows a deleted one again when a new list still holds it", async () => {
    vi.useFakeTimers();
    const retired = answer("Why us", { asked: false, edited: true, text: "Old." });
    const { rerenderWith } = renderGrid(answerServer(), [retired]);
    fireEvent.click(screen.getByRole("button", { name: "Delete my text for Why us" }));
    await tick();
    expect(screen.queryByRole("button", { name: "Delete my text for Why us" })).toBeNull();

    rerenderWith([{ ...retired }]);
    expect(screen.getByRole("button", { name: "Delete my text for Why us" })).toBeInTheDocument();
  });

  it("sends one delete while one is running, however often Retry is pressed", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    server.failing = true;
    renderGrid(server, [answer("Why us", { asked: false, edited: true, text: "Old." })]);
    fireEvent.click(screen.getByRole("button", { name: "Delete my text for Why us" }));
    await tick();

    server.failing = false;
    const gate = deferred<void>();
    server.gates.push(gate);
    const retry = within(within(grid()).getByRole("alert")).getByRole("button", { name: "Retry" });
    fireEvent.click(retry);
    fireEvent.click(retry);
    await tick();
    expect(server.sent).toHaveLength(2);
    gate.resolve();
    await tick();
  });
});

describe("the package link and the re-read", () => {
  it("flushes on a middle click, busy and saying so while it waits", async () => {
    vi.useFakeTimers();
    const server = answerServer();
    const gate = deferred<void>();
    server.gates.push(gate);
    const navigate = vi.fn();
    renderDetail(detail({ job_id: JOB_ID, status: "finished", result: "ok", scope: "full" }), generation(), server, navigate);
    await tick();

    type(WHY, "Aside.");
    const link = screen.getByRole("link", { name: "Open the package" });
    fireEvent(link, new MouseEvent("auxclick", { bubbles: true, button: 1 }));
    await tick();
    expect(puts(server).map((sent) => sent.text)).toEqual(["Aside."]);
    expect(link).toHaveAttribute("aria-busy", "true");
    expect(link).toHaveTextContent("Saving the answers, then opening the package…");

    fireEvent.click(link);
    gate.resolve();
    await tick();
    expect(link).not.toHaveAttribute("aria-busy");
    expect(link).toHaveTextContent("Open the package");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("asks for a re-read when a job ends in failure", async () => {
    vi.useFakeTimers();
    const onGenerated = vi.fn();
    const api = generation(() => Promise.resolve({ ...jobView(), result: "failed", reason: "no model" }));
    renderDetail(detail({ job_id: JOB_ID, status: "running", scope: "full" }), api, answerServer(), () => undefined, onGenerated);
    await tick();
    act(() => api.streams.at(-1)?.end());
    await tick();
    expect(onGenerated).toHaveBeenCalledTimes(1);
  });

  it("asks for a re-read when a lost job, followed again, settles", async () => {
    vi.useFakeTimers();
    const onGenerated = vi.fn();
    let reads = 0;
    const api = generation(() => {
      reads += 1;
      return reads === 1 ? Promise.reject(new Error("the app did not answer")) : Promise.resolve(jobView());
    });
    renderDetail(detail({ job_id: JOB_ID, status: "running", scope: "full" }), api, answerServer(), () => undefined, onGenerated);
    await tick();
    act(() => api.streams.at(-1)?.end());
    await tick();
    expect(onGenerated).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Follow again" }));
    await tick();
    act(() => api.streams.at(-1)?.end());
    await tick();
    expect(onGenerated).toHaveBeenCalledTimes(1);
  });

  it("queues one quiet re-read while a read is in flight, and records a failed one", async () => {
    vi.useFakeTimers();
    const app = fakeApp([offer(5, { hydration: "pasted", answers: [answer(WHY)] })]);
    const { result } = renderHook(() => useMorningList(morningApi(app.fetcher)));
    await tick();
    const gate = deferred<void>();
    app.detailGates.set(5, gate);
    act(() => result.current.select(5));
    act(() => result.current.refreshDetail());
    act(() => result.current.refreshDetail()); // asked twice: still one more read
    app.detailGates.delete(5);
    gate.resolve();
    await tick();
    await tick();
    // The read in flight may predate the change the refresh is for: one more read follows it.
    expect(app.log.filter((line) => line === "GET /api/offers/5")).toHaveLength(2);

    app.detailGates.delete(5);
    app.offers = [];
    act(() => result.current.refreshDetail());
    await tick();
    expect(result.current.detail?.display_no).toBe(5);
    expect(result.current.refreshError).toBe("Offer not read again: no Offer has this id or number.");

    app.offers = [offer(5, { hydration: "pasted", answers: [answer(WHY)] })];
    act(() => result.current.refreshDetail());
    await tick();
    expect(result.current.refreshError).toBeNull();
  });

  it("shows a failed re-read in the pane, its retry reading again", () => {
    const onGenerated = vi.fn();
    render(
      <ToastProvider>
        <OfferDetail
          offer={detail(null)}
          error={null}
          dreamError={null}
          onToggleDream={() => undefined}
          onReload={() => undefined}
          hydrating={false}
          hydrateError={null}
          onHydrate={() => undefined}
          generation={generation()}
          answers={answerServer().api}
          onGenerated={onGenerated}
          refreshError="Offer not read again: the app did not answer."
        />
      </ToastProvider>,
    );
    const banner = screen.getByRole("alert");
    expect(banner).toHaveTextContent("Offer not read again: the app did not answer.");
    fireEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    expect(onGenerated).toHaveBeenCalledTimes(1);
  });
});
