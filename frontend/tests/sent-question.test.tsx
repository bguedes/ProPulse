/**
 * Story 9.6: `Tu l'as envoyée ? [Oui] [Pas encore]` once the pre-filled window closed.
 *
 * While the fill's handed-over window is open or unknown, the Brief reads the question again every
 * 5 s while the page is visible, within one budget per opening; once closed, it asks in the
 * footer's action area. A question there at the opening takes focus; one appearing later is
 * announced politely and leaves the focus alone. `Oui` calls the mark route with the version that
 * fill typed (after `page_acted`, only once the site check is recorded); `Pas encore` dismisses
 * it; a stale fill offers only `Compris`; the return says it is the last time. No timer, closing
 * or re-read ever marks anything.
 */
import { act, fireEvent, render, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ApplicationApi, BriefApplication, MarkedSubmitted } from "../src/api/application";
import { type BriefView, isBriefView } from "../src/api/brief";
import { ApiRequestError, CLIENT_HEADER, type Fetcher } from "../src/api/http";
import type { GenerationApi } from "../src/api/jobs";
import type { OfferDetail as Offer } from "../src/api/offers";
import type { PackageApi } from "../src/api/package";
import type { PrefillApi } from "../src/api/prefill";
import {
  isSentQuestion,
  readSentQuestion,
  SENT_POLL_LIMIT,
  SENT_POLL_MS,
  type SentEvent,
  type SentQuestion,
  type SentQuestionApi,
  type SentQuestionState,
} from "../src/api/sentQuestion";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import {
  SENT_LAST_TIME,
  SENT_QUESTION,
  SENT_QUESTION_PAGE_ACTED,
  SENT_STALE,
  SITE_CHECK_NOT_RECORDED,
} from "../src/copy/sent";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, expectedField, offer } from "./morning-support";
import { type Deferred, deferred } from "./support";

const AT = "2026-10-06T09:40:00.000Z";
const REF = "9a8b7c";

const CV_DOCUMENT = {
  header: { name: "Alex Example", headline: "Architect", location_text: "", contacts: [] },
  summary: ["Architect."],
  experience: [],
  education: [],
  certifications: [],
  languages: [],
};

function hydrated(): Offer {
  return offer(5, {
    hydration: "pasted",
    title: "Solution Architect",
    company: "Acme",
    field_list: {
      ats: "greenhouse",
      recognised: true,
      source: "anticipated",
      registry_version: "1",
      fallback: false,
      fields: [expectedField("First name", { value: "Alex" })],
    },
    job: null,
    answers: [],
  });
}

const IDENTIFIED: BriefApplication = { status: "identified", submitted: null };

function question(changes: Partial<SentQuestion> = {}): SentQuestion {
  return {
    fill_ref: REF,
    package_version: 3,
    page_acted: false,
    site_checked: false,
    window: "closed",
    again: false,
    presumed: false,
    stale: false,
    ...changes,
  };
}

/** The footer shows version 4 (copied after the fill): `Oui` must still send the fill's version 3. */
function briefWith(sent: SentQuestion | null, { footer = true }: { footer?: boolean } = {}): BriefView {
  const base = { ...briefOf(hydrated()), complete: true, prefill_readiness: "ready" as const, sent_question: sent };
  if (!footer) return { ...base, application: null };
  return {
    ...base,
    cv: {
      cv_document: CV_DOCUMENT,
      target_language: "en",
      created_at: "2026-10-06T08:00:00Z",
      tone_violations: [],
      missing_keywords: [],
      section_regularity: { checks: 7, passed: 7, score: 1, failed: [] },
      marker: null,
      package_url: "http://127.0.0.1:8000/offers/5/package",
      package_version: 4,
      source: "baseline",
      overridden: false,
      unjudged: false,
    },
    application: IDENTIFIED,
  };
}

function marked(): MarkedSubmitted {
  return { status: "submitted_manually", from_status: "identified", package_version: 3, at: AT };
}

function idleGeneration(): GenerationApi {
  const never = (): Promise<never> => new Promise(() => undefined);
  return {
    start: never,
    read: never,
    follow: () => ({ readyState: 1, onmessage: null, onerror: null, addEventListener: () => undefined, close: () => undefined }),
  };
}

const NO_COPY: PackageApi = { copy: () => new Promise(() => undefined) };

interface Fakes {
  marks: [number, number][];
  acks: number[];
  records: [number, string, SentEvent][];
  reads: number;
  log: string[];
  application: ApplicationApi;
  prefill: PrefillApi;
  sent: SentQuestionApi;
}

interface FakeOptions {
  markFails?: boolean;
  /** What `acknowledge` answers; `undefined` leaves the API without it. */
  acknowledges?: boolean | undefined;
  /** A pending read per call, instead of `readAnswers`. */
  pending?: Deferred<SentQuestionState>[];
}

function fakes(readAnswers: (SentQuestion | null)[] = [], options: FakeOptions = {}): Fakes {
  const { markFails = false, pending } = options;
  const acknowledges = "acknowledges" in options ? options.acknowledges : true;
  const made: Fakes = {
    marks: [],
    acks: [],
    records: [],
    reads: 0,
    log: [],
    application: {
      markSubmitted: (ref, version) => {
        made.marks.push([ref, version]);
        made.log.push("mark");
        if (markFails) return Promise.reject(new ApiRequestError("package_changed", "a newer version"));
        return Promise.resolve(marked());
      },
    },
    prefill: {
      prefill: () => new Promise(() => undefined),
      ...(acknowledges === undefined
        ? {}
        : {
            acknowledge: (ref: number) => {
              made.acks.push(ref);
              made.log.push("acknowledge");
              return Promise.resolve(acknowledges);
            },
          }),
    },
    sent: {
      read: () => {
        const call = made.reads;
        made.reads += 1;
        if (pending !== undefined) return pending[call]?.promise ?? new Promise(() => undefined);
        const next = readAnswers[Math.min(call, readAnswers.length - 1)] ?? null;
        return Promise.resolve({ question: next, recorded: false });
      },
      record: (ref, fillRef, event) => {
        made.records.push([ref, fillRef, event]);
        return Promise.resolve({ question: null, recorded: true });
      },
    },
  };
  return made;
}

function brief(view: BriefView, made: Fakes) {
  return (
    <ToastProvider>
      <ApplicationBrief
        offer={hydrated()}
        brief={view}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={idleGeneration()}
        navigate={vi.fn()}
        answers={{ save: () => new Promise(() => undefined), clear: () => new Promise(() => undefined) }}
        packageApi={NO_COPY}
        applicationApi={made.application}
        prefillApi={made.prefill}
        sentApi={made.sent}
      />
    </ToastProvider>
  );
}

function renderBrief(view: BriefView, made: Fakes) {
  return render(brief(view, made));
}

function footer(): HTMLElement {
  const found = document.querySelector<HTMLElement>("[data-part='brief-footer']");
  if (found === null) throw new Error("no footer");
  return found;
}

function prompt(): HTMLElement | null {
  return document.querySelector<HTMLElement>("[data-part='sent-question']");
}

function thePrompt(): HTMLElement {
  const found = prompt();
  if (found === null) throw new Error("no question");
  return found;
}

function liveRegion(): HTMLElement {
  const found = document.querySelector<HTMLElement>("[data-part='sent-question-live']");
  if (found === null) throw new Error("no live region");
  return found;
}

async function settle(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

async function tick(ms: number): Promise<void> {
  await act(async () => {
    vi.advanceTimersByTime(ms);
    await Promise.resolve();
    await Promise.resolve();
  });
}

function setVisibility(state: "visible" | "hidden"): void {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
  document.dispatchEvent(new Event("visibilitychange"));
}

afterEach(() => {
  vi.useRealTimers();
  setVisibility("visible");
});

describe("the question appears when the window closes", () => {
  it("waits while the window is open, then asks politely without taking the focus", async () => {
    vi.useFakeTimers();
    const made = fakes([question({ window: "open" }), question()]);
    renderBrief(briefWith(question({ window: "open" })), made);
    const typing = document.createElement("input");
    document.body.append(typing);
    typing.focus();

    expect(prompt()).toBeNull();
    await tick(SENT_POLL_MS);
    expect(made.reads).toBe(1);
    expect(prompt()).toBeNull();
    await tick(SENT_POLL_MS);

    const asked = thePrompt();
    expect(made.reads).toBe(2);
    expect(asked).toHaveTextContent(SENT_QUESTION);
    expect(asked).toHaveAttribute("role", "group");
    expect(document.activeElement).toBe(typing); // a timed read never moves the focus
    expect(liveRegion()).toHaveAttribute("aria-live", "polite");
    expect(within(asked).getAllByRole("button").map((b) => b.textContent)).toEqual(["Oui", "Pas encore"]);
    expect(made.records).toEqual([[5, REF, "shown"]]);
    await tick(SENT_POLL_MS * 10);
    expect(made.reads).toBe(2); // asked: no more reads
    expect(made.marks).toEqual([]);
    typing.remove();
  });

  it("a question there when the Brief opens takes the focus and is not announced twice", async () => {
    const made = fakes();
    renderBrief(briefWith(question()), made);
    await settle();

    expect(document.activeElement).toBe(thePrompt());
    expect(liveRegion()).toHaveAttribute("aria-live", "off");
  });

  it("keeps waiting while the window is unknown", async () => {
    vi.useFakeTimers();
    const made = fakes([question({ window: "unknown" })]);
    renderBrief(briefWith(question({ window: "unknown" })), made);
    for (let read = 0; read < 3; read += 1) await tick(SENT_POLL_MS);

    expect(made.reads).toBe(3);
    expect(prompt()).toBeNull();
    expect(made.records).toEqual([]);
  });

  it("stops reading again after the opening's budget, even across a footer remount", async () => {
    vi.useFakeTimers();
    const made = fakes([question({ window: "open" })]);
    const { rerender } = renderBrief(briefWith(question({ window: "open" })), made);

    for (let read = 0; read < SENT_POLL_LIMIT + 5; read += 1) await tick(SENT_POLL_MS);
    rerender(brief(briefWith(question({ window: "open" }), { footer: false }), made));
    rerender(brief(briefWith(question({ window: "open" })), made));
    await tick(SENT_POLL_MS * 5);

    expect(made.reads).toBe(SENT_POLL_LIMIT);
    expect(prompt()).toBeNull();
  });

  it("pauses while the page is hidden and resumes once visible", async () => {
    vi.useFakeTimers();
    const made = fakes([question({ window: "open" })]);
    renderBrief(briefWith(question({ window: "open" })), made);
    await act(async () => setVisibility("hidden"));
    await tick(SENT_POLL_MS * 4);
    expect(made.reads).toBe(0);

    await act(async () => setVisibility("visible"));
    await tick(SENT_POLL_MS);
    expect(made.reads).toBe(1);
  });

  it("drops a reply when a newer read changed the question meanwhile", async () => {
    vi.useFakeTimers();
    const first = deferred<SentQuestionState>();
    const made = fakes([], { pending: [first] });
    const { rerender } = renderBrief(briefWith(question({ window: "open" })), made);
    await tick(SENT_POLL_MS);
    expect(made.reads).toBe(1);

    // A new press: the Brief read names another fill, still open.
    rerender(brief(briefWith(question({ fill_ref: "newer1", window: "open" })), made));
    await act(async () => first.resolve({ question: question(), recorded: false }));
    await settle();

    expect(prompt()).toBeNull(); // the old fill's closing does not ask about the new one
    expect(made.records).toEqual([]);
  });

  it("asks nothing and reads nothing without a question", async () => {
    vi.useFakeTimers();
    const made = fakes();
    renderBrief(briefWith(null), made);
    await tick(SENT_POLL_MS * 3);

    expect(prompt()).toBeNull();
    expect(made.reads).toBe(0);
    expect(made.records).toEqual([]);
  });

  it("a presumed closing asks without recording a showing", async () => {
    const made = fakes();
    renderBrief(briefWith(question({ presumed: true })), made);
    await settle();

    expect(thePrompt()).toHaveTextContent(SENT_QUESTION);
    expect(made.records).toEqual([]);
  });
});

describe("the answers", () => {
  it("Oui marks the version that fill typed, through the mark route, and shows the submitted line", async () => {
    const made = fakes();
    renderBrief(briefWith(question()), made);
    await settle();

    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Oui" }));
    await settle();

    expect(made.marks).toEqual([[5, 3]]); // not the footer's version 4
    expect(made.acks).toEqual([]);
    expect(prompt()).toBeNull();
    const line = footer().querySelector<HTMLElement>("[data-part='submitted']");
    expect(line?.textContent).toContain("v3");
    expect(document.activeElement).toBe(line);
  });

  it("a refused Oui says why and keeps the question", async () => {
    const made = fakes([], { markFails: true });
    renderBrief(briefWith(question()), made);
    await settle();

    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Oui" }));
    await settle();

    expect(within(thePrompt()).getByRole("alert")).toHaveTextContent("a newer version");
    expect(footer().querySelector("[data-part='mark-submitted']")).not.toBeNull();
  });

  it("Pas encore dismisses it for that fill, marks nothing, and Mark as submitted stays", async () => {
    const made = fakes();
    renderBrief(briefWith(question()), made);
    await settle();

    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Pas encore" }));
    await settle();

    expect(made.records).toEqual([
      [5, REF, "shown"],
      [5, REF, "not_yet"],
    ]);
    expect(prompt()).toBeNull();
    expect(made.marks).toEqual([]);
    expect(footer().querySelector("[data-part='mark-submitted']")).not.toBeNull();
  });

  it("a stale fill points to Mark as submitted and offers only Compris, which marks nothing", async () => {
    const made = fakes();
    renderBrief(briefWith(question({ stale: true })), made);
    await settle();

    expect(thePrompt()).toHaveTextContent(SENT_STALE);
    const buttons = within(thePrompt()).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual(["Compris"]);
    fireEvent.click(buttons[0] as HTMLElement);
    await settle();

    expect(made.records.at(-1)).toEqual([5, REF, "not_yet"]);
    expect(made.marks).toEqual([]);
    expect(prompt()).toBeNull();
  });

  it("both answers are reachable by keyboard", async () => {
    const made = fakes();
    renderBrief(briefWith(question()), made);
    await settle();

    const [yes, notYet] = within(thePrompt()).getAllByRole("button");
    for (const button of [yes, notYet]) {
      expect(button?.tagName).toBe("BUTTON");
      expect(button).not.toHaveAttribute("tabindex", "-1");
      expect(button).not.toBeDisabled();
    }
  });
});

describe("on the next opening", () => {
  it("the return says it is the last time, recorded once for that opening", async () => {
    const made = fakes();
    const { unmount } = renderBrief(briefWith(question({ again: true })), made);
    await settle();

    expect(thePrompt()).toHaveTextContent(SENT_LAST_TIME);
    expect(made.records).toEqual([[5, REF, "shown"]]);
    unmount();

    renderBrief(briefWith(null), made);
    await settle();
    expect(prompt()).toBeNull();
    expect(made.records).toHaveLength(1);
  });

  it("a first showing does not say it is the last time", async () => {
    renderBrief(briefWith(question()), fakes());
    await settle();

    expect(thePrompt()).not.toHaveTextContent(SENT_LAST_TIME);
  });

  it("a footer remount in the same opening posts no second showing", async () => {
    const made = fakes();
    const { rerender } = renderBrief(briefWith(question()), made);
    await settle();
    rerender(brief(briefWith(question(), { footer: false }), made));
    rerender(brief(briefWith(question()), made));
    await settle();

    expect(thePrompt()).toBeInTheDocument();
    expect(made.records).toEqual([[5, REF, "shown"]]);
  });

  it("a question shown in this opening stays when a later read stops naming it", async () => {
    const made = fakes();
    const { rerender } = renderBrief(briefWith(question({ again: true })), made);
    await settle();

    rerender(brief(briefWith(null), made));
    await settle();

    expect(thePrompt()).toBeInTheDocument();
  });
});

describe("after page_acted", () => {
  it("has its own wording, and Oui records the site check before the mark", async () => {
    const made = fakes();
    renderBrief(briefWith(question({ page_acted: true })), made);
    await settle();

    expect(thePrompt()).toHaveTextContent(SENT_QUESTION_PAGE_ACTED);
    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Oui" }));
    await settle();

    expect(made.log).toEqual(["acknowledge", "mark"]);
    expect(made.marks).toEqual([[5, 3]]);
  });

  it.each([
    ["the check is not recorded", false],
    ["there is no way to record it", undefined],
  ])("marks nothing when %s", async (_case, acknowledges) => {
    const made = fakes([], { acknowledges });
    renderBrief(briefWith(question({ page_acted: true })), made);
    await settle();

    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Oui" }));
    await settle();

    expect(made.marks).toEqual([]);
    expect(within(thePrompt()).getByRole("alert")).toHaveTextContent(SITE_CHECK_NOT_RECORDED);
  });

  it("needs no acknowledgement when the site check was already recorded", async () => {
    const made = fakes([], { acknowledges: false });
    renderBrief(briefWith(question({ page_acted: true, site_checked: true })), made);
    await settle();

    fireEvent.click(within(thePrompt()).getByRole("button", { name: "Oui" }));
    await settle();

    expect(made.acks).toEqual([]);
    expect(made.marks).toEqual([[5, 3]]);
  });
});

describe("nothing else ever marks", () => {
  it("no timer, closing, re-read or showing reaches the mark route", async () => {
    vi.useFakeTimers();
    const made = fakes([question({ window: "open" }), question(), null]);
    const { unmount } = renderBrief(briefWith(question({ window: "open" })), made);
    for (let read = 0; read < 20; read += 1) await tick(SENT_POLL_MS);
    unmount();
    renderBrief(briefWith(question({ again: true })), made);
    await tick(60 * 60 * 1000);

    expect(made.marks).toEqual([]);
    expect(made.acks).toEqual([]);
    expect(made.records.every(([, , event]) => event === "shown")).toBe(true);
  });
});

describe("the wire", () => {
  it("reads the question and refuses a malformed one", () => {
    expect(isSentQuestion(question())).toBe(true);
    expect(isSentQuestion(question({ window: "unknown" }))).toBe(true);
    expect(isSentQuestion(question({ window: "ajar" as SentQuestion["window"] }))).toBe(false);
    expect(isSentQuestion(question({ window: "open", presumed: true }))).toBe(false);
    expect(isSentQuestion({ ...question(), package_version: 0 })).toBe(false);
    expect(isSentQuestion({ ...question(), fill_ref: "" })).toBe(false);
    expect(isBriefView(briefWith(question()))).toBe(true);
    expect(isBriefView({ ...briefWith(null), sent_question: { fill_ref: REF } })).toBe(false);
  });

  it("the re-read carries the client header", async () => {
    const seen: RequestInit[] = [];
    const fetcher: Fetcher = (_input, init) => {
      seen.push(init ?? {});
      const body = JSON.stringify({ ok: true, data: { question: null, recorded: false }, error: null, meta: {} });
      return Promise.resolve(new Response(body, { status: 200, headers: { "Content-Type": "application/json" } }));
    };

    await readSentQuestion(5, fetcher);

    const headers = seen[0]?.headers as Record<string, string>;
    expect(seen[0]?.method).toBe("GET");
    expect(headers[CLIENT_HEADER]).toBe("app");
  });
});
