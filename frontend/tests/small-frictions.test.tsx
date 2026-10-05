/**
 * Story 9.1, the small frictions: the listing and apply URLs are links to a new tab with a copy
 * button, `Coller l'annonce` reads the clipboard on its click only, and `Generate package` waits,
 * with its reason, while the server says it may not start yet.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { GenerationApi, JobView } from "../src/api/jobs";
import {
  type GenerationReadiness,
  MAX_POSTING_LENGTH,
  type OfferDetail as Offer,
  readOffer,
  scoreOffer,
} from "../src/api/offers";
import { jobBoardOf } from "../src/clipboard/jobBoards";
import type { ClipboardReader } from "../src/clipboard/readText";
import { GenerationPanel } from "../src/components/GenerationPanel";
import { HydrateForm } from "../src/components/HydrateForm";
import { OfferDetail } from "../src/components/OfferDetail";
import { READINESS_POLL_LIMIT_MS, READINESS_POLL_MS } from "../src/components/ReadinessGate";
import { UrlText } from "../src/components/UrlText";
import {
  CLIPBOARD_UNREADABLE,
  NEEDS_POSTING_TO_GENERATE,
  NOT_HYDRATED_TO_GENERATE,
  PASTE_POSTING,
  POSTING_PASTED,
  SCORE_NOW,
  SCORE_PENDING,
  URL_PASTED,
} from "../src/copy/offers";
import { morningApi } from "../src/offers/useMorningList";
import { ToastProvider } from "../src/toast/ToastProvider";
import { fakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

const LISTING = "https://www.linkedin.com/jobs/view/9";
const APPLY = "https://boards.greenhouse.io/acme/jobs/42";
const POSTING = "Solution Architect, GenAI. Paris, hybrid. You will design RAG platforms.";
const PANEL = "Generate package";

afterEach(() => {
  vi.useRealTimers();
});

function detailPane(detail: Offer) {
  return (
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
      />
    </ToastProvider>
  );
}

function expectNewTabLink(link: HTMLElement, url: string): void {
  expect(link).toHaveAttribute("href", url);
  expect(link).toHaveAttribute("target", "_blank");
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
  expect(link).toHaveTextContent(url);
}

// --------------------------------------------------------------------------------- links

describe("the URLs are links", () => {
  it("links the listing and the apply URL of the detail, to a new tab, keyboard-reachable", () => {
    render(detailPane(offer(9, { listing_url: LISTING, apply_url: APPLY })));

    const listing = screen.getByRole("link", { name: LISTING });
    expectNewTabLink(listing, LISTING);
    expectNewTabLink(screen.getByRole("link", { name: APPLY }), APPLY);
    listing.focus();
    expect(listing).toHaveFocus();
  });

  it.each([["javascript:alert(1)"], ["ftp://files.example.com/job.pdf"], ["www.example.com/job"], ["https://"]])(
    "shows %s as selectable plain text, never as a link, with no copy button",
    (value) => {
      render(<UrlText url={value} />);

      expect(screen.queryByRole("link")).toBeNull();
      expect(screen.queryByRole("button")).toBeNull();
      expect(screen.getByText(value)).toHaveClass("select-all");
    },
  );

  it("puts a copier button beside a link, which copies the URL and says so in one word", async () => {
    const copied: string[] = [];
    render(<UrlText url={APPLY} copy={(text) => Promise.resolve(void copied.push(text))} />);

    await userEvent.setup().click(screen.getByRole("button", { name: `Copier ${APPLY}` }));

    expect(copied).toEqual([APPLY]);
    await waitFor(() => expect(document.querySelector("[data-part='url-copied']")).toHaveTextContent("copié"));
  });

  it("says échec when the copy is refused", async () => {
    render(<UrlText url={APPLY} copy={() => Promise.reject(new Error("denied"))} />);

    await userEvent.setup().click(screen.getByRole("button", { name: `Copier ${APPLY}` }));

    await waitFor(() => expect(document.querySelector("[data-part='url-copied']")).toHaveTextContent("échec"));
  });
});

// ------------------------------------------------------------------------- Coller l'annonce

function clipboardOf(read: () => Promise<string>): { reader: () => ClipboardReader; calls: () => number } {
  const readText = vi.fn(read);
  return { reader: () => ({ readText }), calls: () => readText.mock.calls.length };
}

function renderForm(reader: () => ClipboardReader | null, onHydrate = vi.fn(), hydrating = false) {
  const view = render(
    <HydrateForm displayNo={9} hydrating={hydrating} error={null} onHydrate={onHydrate} clipboard={reader} />,
  );
  const form = screen.getByRole("region", { name: "Full text" });
  return {
    view,
    form,
    onHydrate,
    posting: within(form).getByRole("textbox", { name: /Full posting/ }),
    applyUrl: within(form).getByRole("textbox", { name: /Apply URL/ }),
    paste: within(form).getByRole("button", { name: PASTE_POSTING }),
    store: () => within(form).getByRole("button", { name: "Store the text" }),
    line: () => form.querySelector("[data-part='paste-line']"),
  };
}

describe("Coller l'annonce", () => {
  it("never reads the clipboard on load, focus or selection", async () => {
    const clipboard = clipboardOf(() => Promise.resolve(POSTING));
    const { posting, applyUrl } = renderForm(clipboard.reader);
    const user = userEvent.setup();

    await user.click(posting);
    await user.click(applyUrl);
    await user.tab();

    expect(clipboard.calls()).toBe(0);
  });

  it("fills the posting field on its click, says so, focuses Store, and stores nothing yet", async () => {
    const clipboard = clipboardOf(() => Promise.resolve(POSTING));
    const { posting, paste, onHydrate, store, line } = renderForm(clipboard.reader);
    const user = userEvent.setup();

    await user.click(paste);

    await waitFor(() => expect(posting).toHaveValue(POSTING));
    expect(line()).toHaveTextContent(POSTING_PASTED);
    expect(line()).toHaveAttribute("aria-live", "polite");
    await waitFor(() => expect(store()).toHaveFocus());
    expect(onHydrate).not.toHaveBeenCalled();
    await user.click(store());
    expect(onHydrate).toHaveBeenCalledWith(POSTING, "");
  });

  it("puts a single http(s) line in the apply URL field instead", async () => {
    const { posting, applyUrl, paste, line } = renderForm(clipboardOf(() => Promise.resolve(`  ${APPLY}\n`)).reader);

    await userEvent.setup().click(paste);

    await waitFor(() => expect(applyUrl).toHaveValue(APPLY));
    expect(posting).toHaveValue("");
    expect(line()).toHaveTextContent(URL_PASTED);
  });

  it.each([
    ["https://www.linkedin.com/jobs/view/4242", "Lien LinkedIn : ouvre l'annonce, copie son texte, puis Coller l'annonce."],
    ["https://fr.indeed.com/viewjob?jk=1", "Lien indeed.com"],
    ["https://www.indeed.com.au/job/1", "Lien indeed.com.au"],
  ])("never takes the job-board link %s as the apply URL", async (url, notice) => {
    const { posting, applyUrl, paste, line } = renderForm(clipboardOf(() => Promise.resolve(url)).reader);

    await userEvent.setup().click(paste);

    await waitFor(() => expect(line()).toHaveTextContent(notice));
    expect(applyUrl).toHaveValue("");
    expect(posting).toHaveValue("");
  });

  it("mirrors the server's job-board denylist", () => {
    expect(jobBoardOf("www.linkedin.com")).toBe("linkedin.com");
    expect(jobBoardOf("lnkd.in")).toBe("lnkd.in");
    expect(jobBoardOf("de.indeed.com")).toBe("indeed.com");
    expect(jobBoardOf("stepstone.de")).toBe("stepstone.de");
    expect(jobBoardOf("boards.greenhouse.io")).toBeNull();
    expect(jobBoardOf("notlinkedin.com")).toBeNull();
  });

  it("refuses a text over the limit whole, never cut", async () => {
    const huge = "x".repeat(MAX_POSTING_LENGTH + 1);
    const { posting, paste, line } = renderForm(clipboardOf(() => Promise.resolve(huge)).reader);

    await userEvent.setup().click(paste);

    await waitFor(() => expect(line()).toHaveTextContent("dépasse 100 000 caractères"));
    expect(posting).toHaveValue("");
  });

  it("asks before replacing what is typed: Non keeps it, Oui replaces it", async () => {
    const { posting, paste, form } = renderForm(clipboardOf(() => Promise.resolve(POSTING)).reader);
    const user = userEvent.setup();
    await user.type(posting, "my own notes");

    await user.click(paste);
    const confirm = await within(form).findByText("Remplacer le texte saisi ?");
    await user.click(within(form).getByRole("button", { name: "Non" }));
    expect(posting).toHaveValue("my own notes");
    expect(confirm).not.toBeInTheDocument();

    await user.click(paste);
    await user.click(await within(form).findByRole("button", { name: "Oui" }));
    expect(posting).toHaveValue(POSTING);
  });

  it.each([
    ["a refused permission", () => Promise.reject(new DOMException("denied", "NotAllowedError"))],
    ["an empty clipboard", () => Promise.resolve("")],
    ["only whitespace", () => Promise.resolve("  \n ")],
  ])("on %s, says so in one line, focuses the posting field and changes nothing", async (_, read) => {
    const { posting, applyUrl, paste, onHydrate, line } = renderForm(clipboardOf(read).reader);
    const user = userEvent.setup();
    await user.type(applyUrl, "https://kept.example.com/x");

    await user.click(paste);

    await waitFor(() => expect(line()).toHaveTextContent(CLIPBOARD_UNREADABLE));
    expect(posting).toHaveFocus();
    expect(posting).toHaveValue("");
    expect(applyUrl).toHaveValue("https://kept.example.com/x");
    expect(onHydrate).not.toHaveBeenCalled();
    expect(line()).toHaveAttribute("lang", "fr");
  });

  it("clears the unreadable line once a field changes", async () => {
    const { posting, paste, line } = renderForm(() => null);
    const user = userEvent.setup();
    await user.click(paste);
    await waitFor(() => expect(line()).toHaveTextContent(CLIPBOARD_UNREADABLE));

    await user.type(posting, "a");

    expect(line()).not.toHaveTextContent(CLIPBOARD_UNREADABLE);
  });

  it("ignores a clipboard answer that arrives after Store started", async () => {
    let answer: (text: string) => void = () => undefined;
    const reader = () => ({ readText: () => new Promise<string>((resolve) => (answer = resolve)) });
    const { posting, applyUrl, paste, store, onHydrate } = renderForm(reader);
    const user = userEvent.setup();
    await user.type(applyUrl, APPLY);

    await user.click(paste);
    await user.click(store());
    await act(async () => answer(POSTING));

    expect(onHydrate).toHaveBeenCalledWith("", APPLY);
    expect(posting).toHaveValue("");
  });

  it("ignores a clipboard answer that arrives after the form left", async () => {
    let answer: (text: string) => void = () => undefined;
    const reader = () => ({ readText: () => new Promise<string>((resolve) => (answer = resolve)) });
    const { paste, view } = renderForm(reader);

    await userEvent.setup().click(paste);
    view.unmount();

    await act(async () => answer(POSTING)); // no state set on an unmounted form, no throw
  });
});

// --------------------------------------------------------------------- the generate button

function idleApi(): GenerationApi & { started: number } {
  const api = {
    started: 0,
    start: () => {
      api.started += 1;
      return Promise.reject(new Error("not in this test"));
    },
    read: (): Promise<JobView> => Promise.reject(new Error("not in this test")),
    follow: () => {
      throw new Error("not in this test");
    },
  };
  return api;
}

function panel(
  readiness: GenerationReadiness | null,
  api: GenerationApi = idleApi(),
  more: Partial<Parameters<typeof GenerationPanel>[0]> = {},
) {
  return <GenerationPanel displayNo={5} job={null} api={api} readiness={readiness} {...more} />;
}

function reasonOf(button: HTMLElement): HTMLElement | null {
  return document.getElementById(button.getAttribute("aria-describedby") ?? "");
}

function finished(result: "ok" | "failed"): JobView {
  return {
    job_id: "01900000-0000-7000-8000-00000000a001",
    offer_id: "01900000-0000-7000-8000-000000000005",
    display_no: 5,
    url: "/offers/5/package",
    status: "finished",
    result,
    reason: result === "ok" ? null : "the model failed",
    force: false,
    scope: "full",
    summary: {
      tone_flags: 0,
      keyword_flags: 0,
      answers: 0,
      answer_flags: 0,
      answers_result: null,
      answers_reason: null,
      answers_unchecked: 0,
    },
    created_at: "2026-09-30T08:00:00.000Z",
    finished_at: "2026-09-30T08:01:00.000Z",
    events: [],
  } as unknown as JobView;
}

describe("Generate package waits for the server's readiness", () => {
  it("is disabled with `Score en cours…`, tied by aria-describedby, then enabled once ready", async () => {
    const api = idleApi();
    const { rerender } = render(panel({ state: "scoring" }, api));

    const button = screen.getByRole("button", { name: PANEL });
    expect(button).toBeDisabled();
    expect(reasonOf(button)).toHaveTextContent(SCORE_PENDING);
    expect(reasonOf(button)).toHaveAttribute("lang", "fr");
    await userEvent.setup().click(button);
    expect(api.started).toBe(0);

    rerender(panel({ state: "ready" }, api));

    const ready = screen.getByRole("button", { name: PANEL });
    expect(ready).toBeEnabled();
    expect(ready).not.toHaveAttribute("aria-describedby");
  });

  it.each([
    [{ state: "score_parked", reason: "cost_cap", retry_on: "2026-11-01" } as const, "plafond de coût du mois atteint ; nouvel essai le 1er novembre"],
    [{ state: "score_parked", reason: "max_failures", retry_on: null } as const, "les modèles n'ont pas répondu"],
    [{ state: "score_parked", reason: "precondition", retry_on: "2026-11-01" } as const, "companion criteria set"],
    [{ state: "scoring_failed" } as const, "Le score a échoué"],
    [{ state: "no_cv" } as const, "Aucun CV importé"],
    [{ state: "not_hydrated" } as const, NOT_HYDRATED_TO_GENERATE],
    [{ state: "needs_posting" } as const, NEEDS_POSTING_TO_GENERATE],
    [{ state: "hidden" } as const, "offer unhide 5"],
  ])("renders %o as its reason", (readiness, text) => {
    render(panel(readiness));

    const button = screen.getByRole("button", { name: PANEL });
    expect(button).toBeDisabled();
    expect(reasonOf(button)).toHaveTextContent(text);
    if (readiness.state === "needs_posting") expect(reasonOf(button)).not.toHaveTextContent(SCORE_PENDING);
  });

  it("names the criteria, not the CV, for a precondition park", () => {
    render(panel({ state: "score_parked", reason: "precondition" }));

    const reason = reasonOf(screen.getByRole("button", { name: PANEL }));
    expect(reason).toHaveTextContent("critères");
    expect(reason).not.toHaveTextContent("CV");
  });

  it("offers Noter maintenant after a failure or a park, which scores now then reads again", async () => {
    const scored: number[] = [];
    const refresh = vi.fn();
    render(
      panel({ state: "scoring_failed" }, idleApi(), {
        rescore: (ref: number) => Promise.resolve(void scored.push(ref)),
        onGenerated: refresh,
      }),
    );

    await userEvent.setup().click(screen.getByRole("button", { name: SCORE_NOW }));

    expect(scored).toEqual([5]);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  });

  it("shows why Noter maintenant was refused, and reads again", async () => {
    const refresh = vi.fn();
    render(
      panel({ state: "score_parked", reason: "cost_cap" }, idleApi(), {
        rescore: () => Promise.reject(new Error("the SCORER model refused")),
        onGenerated: refresh,
      }),
    );

    await userEvent.setup().click(screen.getByRole("button", { name: SCORE_NOW }));

    expect(await screen.findByText(/Score non lancé : the SCORER model refused/)).toBeInTheDocument();
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("offers no Noter maintenant while scoring", () => {
    render(panel({ state: "scoring" }));

    expect(screen.queryByRole("button", { name: SCORE_NOW })).toBeNull();
  });

  it("posts the score with the app's header", async () => {
    const calls: [string, RequestInit | undefined][] = [];
    const fetcher = async (input: string, init?: RequestInit) => {
      calls.push([input, init]);
      return new Response(JSON.stringify({ ok: true, data: {} }), { status: 200 });
    };

    await scoreOffer(5, fetcher);

    expect(calls[0]?.[0]).toBe("/api/offers/5/score");
    expect(calls[0]?.[1]?.method).toBe("POST");
    expect(new Headers(calls[0]?.[1]?.headers).get("X-ProPulse-Client")).toBe("app");
  });

  it("makes Generate again wait in the finished package too", async () => {
    const api = { ...idleApi(), read: () => Promise.resolve(finished("ok")) };
    const job = { job_id: "01900000-0000-7000-8000-00000000a001", status: "finished", result: "ok", scope: "full" } as const;
    render(<GenerationPanel displayNo={5} job={job} api={api} readiness={{ state: "scoring" }} />);

    const again = await screen.findByRole("button", { name: "Generate again" });
    expect(again).toBeDisabled();
    expect(reasonOf(again)).toHaveTextContent(SCORE_PENDING);
  });

  it("keeps the ended job's banner without a retry, and its start waiting, while not ready", async () => {
    const api = { ...idleApi(), read: () => Promise.resolve(finished("failed")) };
    const job = { job_id: "01900000-0000-7000-8000-00000000a001", status: "finished", result: "failed", scope: "full" } as const;
    render(<GenerationPanel displayNo={5} job={job} api={api} readiness={{ state: "scoring" }} />);

    const start = await screen.findByRole("button", { name: PANEL });
    expect(start).toBeDisabled();
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
    expect(screen.getAllByText(/the model failed/).length).toBeGreaterThan(0);
  });

  it("clears a stale refusal once the readiness changes", async () => {
    const api = {
      ...idleApi(),
      start: () => Promise.reject(new Error("Offer #5 is not scored yet")),
    };
    const { rerender } = render(panel({ state: "ready" }, api));
    await userEvent.setup().click(screen.getByRole("button", { name: PANEL }));
    expect(await screen.findByText(/not scored yet/)).toBeInTheDocument();

    rerender(panel({ state: "scoring" }, api));

    expect(screen.queryByText(/not scored yet/)).toBeNull();
  });

  it("stays as before without a readiness: enabled", () => {
    render(panel(null));

    expect(screen.getByRole("button", { name: PANEL })).toBeEnabled();
  });

  it("stays enabled in the detail pane when the server could not say (the CV store failed)", () => {
    render(detailPane(offer(5, { hydration: "pasted", generation_readiness: null })));

    expect(screen.getByRole("button", { name: PANEL })).toBeEnabled();
  });

  it("reads the readiness from the Offer detail, refusing a reason without a parked Score", async () => {
    const answer = (readiness: unknown) => async () =>
      new Response(JSON.stringify({ ok: true, data: { ...offer(5), generation_readiness: readiness } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });

    await expect(readOffer(5, answer({ state: "needs_posting", reason: null }))).resolves.toMatchObject({
      generation_readiness: { state: "needs_posting" },
    });
    await expect(
      readOffer(5, answer({ state: "score_parked", reason: "cost_cap", retry_on: "2026-11-01" })),
    ).resolves.toBeDefined();
    await expect(readOffer(5, answer({ state: "scoring", reason: "cost_cap" }))).rejects.toThrow();
    await expect(readOffer(5, answer({ state: "ready", retry_on: "2026-11-01" }))).rejects.toThrow();
    await expect(readOffer(5, answer({ state: "later" }))).rejects.toThrow();
  });
});

// ------------------------------------------------------------- the real flow, no rerender

describe("the Score landing enables the button by itself", () => {
  async function pickScoring() {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const scoring = offer(5, { hydration: "pasted", generation_readiness: { state: "scoring" } });
    const app = fakeApp([scoring]);
    osColourScheme(false);
    render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(1));
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(within(list).getByRole("option"));
    const button = await screen.findByRole("button", { name: PANEL });
    expect(button).toBeDisabled();
    return { app, scoring };
  }

  it("reads the detail again every 5 s while scoring, and enables once ready", async () => {
    const { app, scoring } = await pickScoring();
    const reads = () => app.log.filter((line) => line === "GET /api/offers/5").length;
    const before = reads();

    await act(async () => vi.advanceTimersByTimeAsync(READINESS_POLL_MS));
    await waitFor(() => expect(reads()).toBe(before + 1));
    expect(screen.getByRole("button", { name: PANEL })).toBeDisabled();

    app.offers = [{ ...scoring, score: 81, score_band: "high", generation_readiness: { state: "ready" } }];
    await act(async () => vi.advanceTimersByTimeAsync(READINESS_POLL_MS));

    await waitFor(() => expect(screen.getByRole("button", { name: PANEL })).toBeEnabled());
    const settled = reads();
    await act(async () => vi.advanceTimersByTimeAsync(READINESS_POLL_MS * 3));
    expect(reads()).toBe(settled); // ready: no more reads of its own
  });

  it("stops reading after 10 minutes", async () => {
    const { app } = await pickScoring();
    const reads = () => app.log.filter((line) => line === "GET /api/offers/5").length;

    await act(async () => vi.advanceTimersByTimeAsync(READINESS_POLL_LIMIT_MS + READINESS_POLL_MS));
    const after = reads();
    await act(async () => vi.advanceTimersByTimeAsync(READINESS_POLL_MS * 4));

    // The list's own 30 s refresh may still read it; the pane's 5 s reads have stopped.
    expect(reads() - after).toBeLessThanOrEqual(1);
  });
});
