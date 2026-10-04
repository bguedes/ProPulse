/**
 * Story 4.4: the deliberation overlay. `Inspect Judge` or `E` on the Brief opens an inline panel
 * (never a modal) that reads the latest stored Ensemble run on open, and shows the three
 * candidates in the fixed order `ats`, `recruiter`, `balanced`, each with five labelled
 * scorelines and the Judge's verdict, the winner stamped and labelled in text.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  type CandidateView,
  ENSEMBLE_NOT_RUN,
  type EnsembleApi,
  type EnsembleRunView,
  isEnsembleRunView,
  latestEnsemble,
  latestEnsemblePath,
} from "../src/api/ensemble";
import { ApiRequestError, type Fetcher } from "../src/api/http";
import type { GenerationApi, EventSourceLike } from "../src/api/jobs";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { candidateSlots } from "../src/components/EnsembleOverlay";
import { useEscape } from "../src/keyboard/useEscape";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, offer } from "./morning-support";
import { deferred } from "./support";
import { readSource } from "./source-scan";

const RUN_ID = "01900000-0000-7000-8000-00000000e001";

function kept(adapter: CandidateView["adapter"], score: number, verdict: string | null = `${adapter} verdict.`): CandidateView {
  const roles = { ats: "ENSEMBLE_ATS", recruiter: "ENSEMBLE_RECRUITER", balanced: "ENSEMBLE_BALANCED" } as const;
  return {
    adapter,
    role: roles[adapter],
    status: "kept",
    duration_ms: 1200,
    gate_duration_ms: 40,
    sections: ["summary", "experience"],
    missing_keywords: [],
    keyword_recall: verdict === null ? null : score,
    narrative_coherence: verdict === null ? null : score - 1,
    tone_alignment: verdict === null ? null : score - 2,
    section_header_regularity: 86,
    factual_preservation: "enforced",
    verdict,
  };
}

function run(changes: Partial<EnsembleRunView> = {}): EnsembleRunView {
  return {
    display_no: 5,
    run_id: RUN_ID,
    created_at: "2026-10-03T08:00:00Z",
    status: "ok",
    reason: null,
    winner: "recruiter",
    rationale: "The recruiter draft reads best and keeps every claim.",
    judge_failure: null,
    judge_order: ["recruiter", "balanced", "ats"],
    // Deliberately out of order: the cards keep their own.
    survivors: [kept("balanced", 70), kept("recruiter", 91), kept("ats", 82)],
    discarded: [],
    dropped: [],
    ...changes,
  };
}

const DEGRADED = run({
  status: "degraded",
  reason: "ats discarded by claims, tone; balanced dropped: timeout",
  survivors: [kept("recruiter", 91)],
  discarded: [
    {
      adapter: "ats",
      role: "ENSEMBLE_ATS",
      status: "discarded",
      duration_ms: 900,
      gate_duration_ms: 30,
      failures: [
        { gate: "claims", codes: ["fabricated:unsupported:ab12"] },
        { gate: "tone", codes: ["em_dash"] },
      ],
    },
  ],
  dropped: [{ adapter: "balanced", role: "ENSEMBLE_BALANCED", status: "dropped", duration_ms: 60000, reason: "timeout" }],
  judge_order: ["recruiter"],
});

const JUDGE_UNAVAILABLE = run({
  status: "judge_unavailable",
  reason: "judge unavailable: timeout",
  winner: null,
  rationale: null,
  judge_failure: "timeout",
  survivors: [kept("ats", 0, null), kept("recruiter", 0, null), kept("balanced", 0, null)],
});

const NO_SURVIVOR = run({
  status: "no_survivor",
  reason: "ats discarded by tone; recruiter discarded by language; balanced dropped: ValueError",
  winner: null,
  rationale: null,
  judge_order: [],
  survivors: [],
  discarded: [
    { adapter: "ats", role: "ENSEMBLE_ATS", status: "discarded", duration_ms: 1, gate_duration_ms: 1, failures: [{ gate: "tone", codes: [] }] },
    {
      adapter: "recruiter",
      role: "ENSEMBLE_RECRUITER",
      status: "discarded",
      duration_ms: 1,
      gate_duration_ms: 1,
      failures: [{ gate: "language", codes: ["detected:de"] }],
    },
  ],
  dropped: [{ adapter: "balanced", role: "ENSEMBLE_BALANCED", status: "dropped", duration_ms: 1, reason: "ValueError" }],
});

class IdleStream implements EventSourceLike {
  readyState = 1;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  addEventListener(): void {}
  close(): void {
    this.readyState = 2;
  }
}

function idleGeneration(): GenerationApi {
  const never = (): Promise<never> => new Promise(() => undefined);
  return { start: never, read: never, follow: () => new IdleStream() };
}

function stub(...answers: (EnsembleRunView | Error)[]): EnsembleApi & { latest: ReturnType<typeof vi.fn> } {
  const queue = [...answers];
  const latest = vi.fn((_ref: number) => {
    const next = queue.length > 1 ? queue.shift() : queue[0];
    return next instanceof Error ? Promise.reject(next) : Promise.resolve(next as EnsembleRunView);
  });
  return { latest };
}

/** A modal's Escape layer, as the cost cap modal registers it. */
function ModalLayer() {
  useEscape(() => undefined, true, true);
  return null;
}

function renderBrief(api: EnsembleApi, { withInput = false, withModal = false } = {}): void {
  const row = offer(5, { hydration: "pasted", title: "Solution Architect", company: "Acme", job: null });
  render(
    <ToastProvider>
      {withInput ? <input aria-label="Scratch" /> : null}
      {withModal ? <ModalLayer /> : null}
      <ApplicationBrief
        offer={row}
        brief={briefOf(row)}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={idleGeneration()}
        navigate={vi.fn()}
        ensembleApi={api}
      />
    </ToastProvider>,
  );
}

function opener(): HTMLElement {
  return screen.getByRole("button", { name: "Inspect Judge" });
}

function overlay(): HTMLElement {
  return screen.getByRole("complementary", { name: "Judge deliberation" });
}

function cards(): HTMLElement[] {
  return within(overlay()).getAllByRole("article");
}

function card(name: string): HTMLElement {
  return within(overlay()).getByRole("article", { name });
}

async function pressE(): Promise<void> {
  await userEvent.keyboard("e");
}

describe("opening the overlay", () => {
  it("shows ats, recruiter and balanced in that order on E, the recruiter stamped and labelled; Escape closes it and focus returns to the opener", async () => {
    renderBrief(stub(run()));

    await pressE();

    await screen.findByRole("article", { name: "Human reader" });
    expect(cards().map((article) => article.getAttribute("data-adapter"))).toEqual(["ats", "recruiter", "balanced"]);
    expect(cards().map((article) => within(article).getByRole("heading", { level: 4 }).textContent)).toEqual([
      "ATS signals",
      "Human reader",
      "Pre-balanced",
    ]);
    const winner = card("Human reader");
    expect(within(winner).getByText("SELECTED")).toBeInTheDocument();
    expect(within(winner).getByText("Winner, picked by the Judge")).toBeInTheDocument();
    for (const article of cards()) {
      expect(within(article).getAllByRole("meter")).toHaveLength(5);
      expect(within(article).getByText(`${article.getAttribute("data-adapter")} verdict.`)).toBeInTheDocument();
    }

    await userEvent.keyboard("{Escape}");

    expect(screen.queryByRole("complementary", { name: "Judge deliberation" })).not.toBeInTheDocument();
    expect(opener()).toHaveFocus();
  });

  it("reads the run on open, not before, and moves focus to the overlay's heading", async () => {
    const api = stub(run());
    renderBrief(api);

    expect(api.latest).not.toHaveBeenCalled();
    await userEvent.click(opener());

    expect(api.latest).toHaveBeenCalledWith(5);
    expect(within(overlay()).getByRole("heading", { level: 3, name: "Judge deliberation" })).toHaveFocus();
    await screen.findByRole("article", { name: "Human reader" });
  });

  it("closes with its close button, focus back on the opener", async () => {
    renderBrief(stub(run()));
    await userEvent.click(opener());
    await screen.findByRole("article", { name: "Human reader" });

    await userEvent.click(within(overlay()).getByRole("button", { name: "Close" }));

    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(opener()).toHaveFocus();
  });

  it("shows a status line while the read is in flight", async () => {
    const pending = deferred<EnsembleRunView>();
    renderBrief({ latest: () => pending.promise });

    await userEvent.click(opener());

    expect(within(overlay()).getByRole("status")).toHaveTextContent("Reading the latest Ensemble run.");
    await act(async () => pending.resolve(run()));
    expect(within(overlay()).queryByRole("status")).not.toBeInTheDocument();
  });

  it("ignores E typed in a field", async () => {
    const api = stub(run());
    renderBrief(api, { withInput: true });

    await userEvent.click(screen.getByRole("textbox", { name: "Scratch" }));
    await pressE();

    expect(screen.getByRole("textbox", { name: "Scratch" })).toHaveValue("e");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(api.latest).not.toHaveBeenCalled();
  });

  it.each(["Shift", "Control", "Alt", "Meta"])("ignores E with %s held", async (modifier) => {
    const api = stub(run());
    renderBrief(api);

    await userEvent.keyboard(`{${modifier}>}e{/${modifier}}`);

    expect(api.latest).not.toHaveBeenCalled();
  });

  it("ignores E while a modal holds the keys", async () => {
    const api = stub(run());
    renderBrief(api, { withModal: true });

    await pressE();

    expect(api.latest).not.toHaveBeenCalled();
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("toggles on E exactly like the button: a second E closes it, focus back on the opener", async () => {
    renderBrief(stub(run()));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    await pressE();

    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(opener()).toHaveFocus();
  });

  it("lays the cards out three across, one per row below the shared breakpoint", async () => {
    renderBrief(stub(run()));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(within(overlay()).getByRole("group", { name: "Candidates" })).toHaveClass("ensemble-candidates");
    const css = readSource("styles/app.css");
    expect(css).toMatch(
      /@media \(width < 1280px\), \(height < 800px\) \{[\s\S]*\.ensemble-candidates \{\s*grid-template-columns: minmax\(0, 1fr\);/,
    );
  });

  it("announces its key and keeps the page behind usable: no dialog, no aria-modal", async () => {
    renderBrief(stub(run()));
    expect(opener()).toHaveAttribute("aria-keyshortcuts", "E");

    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(overlay()).not.toHaveAttribute("aria-modal");
    expect(screen.getByRole("heading", { level: 2, name: "Solution Architect" })).toBeVisible();
    expect(document.querySelector("[inert], [aria-hidden='true'] h2")).toBeNull();
    for (const path of ["components/EnsembleOverlay.tsx", "components/EnsembleCandidateCard.tsx", "components/Scoreline.tsx"]) {
      expect(readSource(path)).not.toMatch(/role=["']dialog["']|aria-modal/);
    }
  });
});

describe("the cards", () => {
  it("keep the fixed order whatever order the run lists them in", () => {
    expect(candidateSlots(run()).map((slot) => slot.adapter)).toEqual(["ats", "recruiter", "balanced"]);
    expect(candidateSlots(NO_SURVIVOR).map((slot) => [slot.adapter, slot.outcome])).toEqual([
      ["ats", "discarded"],
      ["recruiter", "discarded"],
      ["balanced", "dropped"],
    ]);
  });

  it("carry the mono badge, the serif name and the subtitle", async () => {
    renderBrief(stub(run()));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(within(card("ATS signals")).getByText("Candidate A · ATS adapter")).toBeInTheDocument();
    expect(within(card("Human reader")).getByText("Candidate B · recruiter adapter")).toBeInTheDocument();
    expect(within(card("Pre-balanced")).getByText("Candidate C · balanced adapter")).toBeInTheDocument();
    expect(within(card("Human reader")).getByText("Narrative and tone, for the recruiter")).toBeInTheDocument();
  });

  it("label five scorelines with accessible values, factual preservation enforced and never a number", async () => {
    renderBrief(stub(run()));
    await pressE();
    const ats = await screen.findByRole("article", { name: "ATS signals" });

    const meters = within(ats).getAllByRole("meter");
    expect(meters.map((meter) => meter.textContent === "" && meter.getAttribute("aria-labelledby") !== null)).toEqual([
      true,
      true,
      true,
      true,
      true,
    ]);
    const named = (name: string): HTMLElement => within(ats).getByRole("meter", { name });
    expect(named("Keyword recall")).toHaveAttribute("aria-valuetext", "82 out of 100");
    expect(named("Section-header regularity")).toHaveAttribute("aria-valuetext", "86 out of 100");
    expect(named("Narrative coherence")).toHaveAttribute("aria-valuetext", "81 out of 100");
    expect(named("Tone alignment")).toHaveAttribute("aria-valuetext", "80 out of 100");
    const factual = named("Factual preservation");
    expect(factual).toHaveAttribute("aria-valuetext", "enforced by the claim gate, never scored by the Judge");
    expect(factual).toHaveAttribute("aria-valuenow", "100");
    expect(within(ats).getByText("enforced")).toBeInTheDocument();
  });

  it("fill the winner's bars in vermillion on paper with a 2px vermillion border, the others in ink", async () => {
    renderBrief(stub(run()));
    await pressE();
    const winner = await screen.findByRole("article", { name: "Human reader" });
    const loser = card("ATS signals");

    expect(winner).toHaveClass("border-2", "border-accent-signal", "bg-surface-base");
    expect(loser).toHaveClass("border", "border-text-annotation", "bg-surface-card");
    const fills = (article: HTMLElement): Element[] => [...article.querySelectorAll("[data-part='scoreline-fill']")];
    expect(fills(winner).every((fill) => fill.classList.contains("bg-accent-signal"))).toBe(true);
    expect(fills(loser).every((fill) => fill.classList.contains("bg-text-primary"))).toBe(true);
    expect(within(loser).queryByText("SELECTED")).not.toBeInTheDocument();
    expect(within(loser).queryByText("Winner, picked by the Judge")).not.toBeInTheDocument();
    expect(within(winner).getByText("SELECTED")).toHaveClass("rotate-3");
  });

  it("set the verdict in serif italic after a dashed rule", async () => {
    renderBrief(stub(run()));
    await pressE();
    const winner = await screen.findByRole("article", { name: "Human reader" });

    const verdict = within(winner).getByText("recruiter verdict.");
    expect(verdict).toHaveClass("font-serif", "italic");
    expect(verdict.parentElement).toHaveClass("border-dashed");
  });
});

describe("the header", () => {
  it("states the status, the date, the rationale and the order the Judge saw the candidates in", async () => {
    renderBrief(stub(run()));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    const header = overlay().querySelector<HTMLElement>("[data-part='run-header']");
    expect(header).not.toBeNull();
    const text = header?.textContent ?? "";
    expect(text).toMatch(/Run ok · \d+ October/);
    expect(text).toContain("Judge's rationale: The recruiter draft reads best and keeps every claim.");
    expect(text).toContain("Order shown to the Judge: recruiter, balanced, ATS");
    expect(text).not.toContain("No winner");
  });
});

describe("the run's date", () => {
  it.each([
    // 23:30 local on 31 December 2026, seen on 1 January 2027: its own year is named.
    [new Date(2026, 11, 31, 23, 30), "Run ok · 31 December 2026"],
    // 00:30 local on 1 January 2027: in UTC east of Greenwich it is still 2026.
    [new Date(2027, 0, 1, 0, 30), "Run ok · 1 January"],
  ])("is the browser's local day and year: %s", async (stored, line) => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date(2027, 0, 1, 12, 0));
    try {
      renderBrief(stub(run({ created_at: stored.toISOString() })));
      await pressE();
      await screen.findByRole("article", { name: "Human reader" });

      expect(overlay().querySelector("[data-part='run-status']")).toHaveTextContent(line);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("the edge cases", () => {
  it("degraded: one scored winner card, the two others in their slots with their outcome", async () => {
    renderBrief(stub(DEGRADED));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(cards().map((article) => article.getAttribute("data-adapter"))).toEqual(["ats", "recruiter", "balanced"]);
    expect(within(card("Human reader")).getByText("Winner, picked by the Judge")).toBeInTheDocument();
    expect(within(card("Human reader")).getAllByRole("meter")).toHaveLength(5);
    expect(
      within(card("ATS signals")).getByText(
        "Discarded: failed the claim check (fabricated:unsupported:ab12); failed the tone check (em_dash).",
      ),
    ).toBeInTheDocument();
    expect(within(card("ATS signals")).queryAllByRole("meter")).toHaveLength(0);
    expect(within(card("Pre-balanced")).getByText("Dropped: the model call timed out.")).toBeInTheDocument();
    expect(within(card("Pre-balanced")).queryAllByRole("meter")).toHaveLength(0);
    expect(overlay()).toHaveTextContent("Run degraded");
    // The cards state each outcome: the run's reason is not repeated under them.
    expect(overlay()).not.toHaveTextContent("Reason:");
  });

  it("Judge unavailable: scored cards, no stamp, the header naming the Judge's failure", async () => {
    renderBrief(stub(JUDGE_UNAVAILABLE));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(within(overlay()).queryByText("SELECTED")).not.toBeInTheDocument();
    expect(within(overlay()).queryByText("Winner, picked by the Judge")).not.toBeInTheDocument();
    expect(overlay()).toHaveTextContent("No winner: the Judge gave no decision (timeout).");
    expect(overlay()).toHaveTextContent("Run Judge unavailable");
    const ats = card("ATS signals");
    // The Judge's three criteria are unscored marks, not meters at 0.
    const meterNames = within(ats)
      .getAllByRole("meter")
      .map((meter) => document.getElementById(meter.getAttribute("aria-labelledby") ?? "")?.textContent);
    expect(meterNames).toEqual(["Section-header regularity", "Factual preservation"]);
    expect(within(ats).queryByRole("meter", { name: "Keyword recall" })).not.toBeInTheDocument();
    expect(within(ats).getAllByText("not scored: the Judge gave no decision")).toHaveLength(3);
    expect(within(ats).getAllByText("n/a")).toHaveLength(3);
    expect(within(ats).getByRole("meter", { name: "Section-header regularity" })).toHaveAttribute(
      "aria-valuetext",
      "86 out of 100",
    );
    expect(within(ats).getByText("No verdict: the Judge gave no decision.")).toBeInTheDocument();
  });

  it("no survivor: three outcome cards and the header's reason", async () => {
    renderBrief(stub(NO_SURVIVOR));
    await pressE();
    await screen.findByRole("article", { name: "Human reader" });

    expect(within(overlay()).queryAllByRole("meter")).toHaveLength(0);
    expect(within(card("ATS signals")).getByText("Discarded: failed the tone check.")).toBeInTheDocument();
    expect(
      within(card("Human reader")).getByText("Discarded: failed the language check (detected:de)."),
    ).toBeInTheDocument();
    expect(
      within(card("Pre-balanced")).getByText("Dropped: the model call failed (ValueError)."),
    ).toBeInTheDocument();
    expect(overlay()).toHaveTextContent("No winner: no candidate passed the gates.");
    expect(overlay()).not.toHaveTextContent("Reason:");
  });

  const notRun = (): ApiRequestError =>
    new ApiRequestError(ENSEMBLE_NOT_RUN, "the Ensemble has not run on Offer #5 yet");
  const REASON = "Run the Ensemble on this Offer first: uv run python -m companion offer ensemble 5";
  const reasonLine = (): HTMLElement => screen.getByText(/Run the Ensemble on this Offer first:/);

  it("no run: the reason and the runnable command beside the button, which stays enabled", async () => {
    renderBrief(stub(notRun()));

    await pressE();

    const reason = await screen.findByText(/Run the Ensemble on this Offer first:/);
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(reason).toHaveTextContent(REASON);
    expect(opener()).toBeEnabled();
    expect(opener()).toHaveAccessibleDescription(REASON);
    expect(reason).toHaveFocus();
  });

  it("no run, still: a press reads again and shows the reason again", async () => {
    const api = stub(notRun());
    renderBrief(api);
    await pressE();
    await screen.findByText(/Run the Ensemble on this Offer first:/);

    await userEvent.click(opener());

    await waitFor(() => expect(api.latest).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(reasonLine()).toHaveFocus());
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("no run, then the Ensemble runs: the next press shows the run and the reason goes", async () => {
    renderBrief(stub(notRun(), run()));
    await pressE();
    await screen.findByText(/Run the Ensemble on this Offer first:/);

    await userEvent.click(opener());

    await screen.findByRole("article", { name: "Human reader" });
    expect(screen.queryByText(/Run the Ensemble on this Offer first:/)).not.toBeInTheDocument();
    expect(opener()).not.toHaveAttribute("aria-describedby");
  });

  it("read fails: the inline error banner with a retry that reads again", async () => {
    const api = stub(new ApiRequestError("store_unavailable", "the encrypted store could not be read"), run());
    renderBrief(api);

    await pressE();

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent("Ensemble run not read: the encrypted store could not be read");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));

    await screen.findByRole("article", { name: "Human reader" });
    expect(api.latest).toHaveBeenCalledTimes(2);
    expect(within(overlay()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("a stale answer from a retry, arriving after a newer read, is ignored", async () => {
    const retried = deferred<EnsembleRunView>();
    const newer = deferred<EnsembleRunView>();
    const answers: (() => Promise<EnsembleRunView>)[] = [
      () => Promise.reject(new ApiRequestError("store_unavailable", "store down")),
      () => retried.promise,
      () => newer.promise,
    ];
    let call = 0;
    renderBrief({ latest: () => (answers[Math.min(call++, answers.length - 1)] as () => Promise<EnsembleRunView>)() });
    await pressE();
    const banner = await within(overlay()).findByRole("alert");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await userEvent.click(within(overlay()).getByRole("button", { name: "Close" }));
    await userEvent.click(opener());

    await act(async () => newer.resolve(run({ rationale: "The newer read." })));
    await act(async () => retried.resolve(run({ rationale: "The stale read." })));

    expect(overlay()).toHaveTextContent("Judge's rationale: The newer read.");
    expect(overlay()).not.toHaveTextContent("The stale read.");
  });

  it("an answer that arrives after closing is dropped", async () => {
    const pending = deferred<EnsembleRunView>();
    renderBrief({ latest: () => pending.promise });
    await userEvent.click(opener());
    await userEvent.keyboard("{Escape}");

    await act(async () => pending.resolve(run()));

    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });
});

describe("the read", () => {
  function json(status: number, body: unknown): Response {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }

  it("GETs the latest run's path and checks the answer", async () => {
    const fetcher = vi.fn<Fetcher>(() => Promise.resolve(json(200, { ok: true, data: run(), error: null, meta: {} })));

    await expect(latestEnsemble(5, fetcher)).resolves.toEqual(run());
    expect(fetcher).toHaveBeenCalledWith(latestEnsemblePath(5), expect.objectContaining({ method: "GET" }));
    expect(latestEnsemblePath(5)).toBe("/api/offers/5/ensemble/latest");
  });

  it("answers ensemble_not_run as a refusal with its code", async () => {
    const body = { ok: false, data: null, error: { code: ENSEMBLE_NOT_RUN, message: "not run" }, meta: {} };
    const fetcher: Fetcher = () => Promise.resolve(json(404, body));

    await expect(latestEnsemble(5, fetcher)).rejects.toMatchObject({ code: ENSEMBLE_NOT_RUN });
  });

  it.each([
    ["an unknown status", { status: "partial" }],
    ["an unknown winner", { winner: "poet" }],
    ["a score above 100", { survivors: [{ ...kept("ats", 82), keyword_recall: 140 }] }],
    ["a scored factual preservation", { survivors: [{ ...kept("ats", 82), factual_preservation: 90 }] }],
    ["an unknown gate", { discarded: [{ ...DEGRADED.discarded?.[0], failures: [{ gate: "vibes", codes: [] }] }] }],
    ["a dropped node without a reason", { dropped: [{ adapter: "ats", role: "ENSEMBLE_ATS", status: "dropped", duration_ms: 1 }] }],
    ["an unreadable date", { created_at: "yesterday" }],
    ["a winner that is not a survivor", { ...DEGRADED, winner: "balanced" }],
    ["an ok run without a winner", { winner: null }],
    ["a degraded run without a winner", { ...DEGRADED, winner: null }],
    ["a Judge failure on an ok run", { judge_failure: "timeout" }],
    ["a Judge order naming a non-survivor", { ...DEGRADED, judge_order: ["recruiter", "ats"] }],
    ["an adapter repeated among the survivors", { survivors: [kept("ats", 82), kept("ats", 70), kept("recruiter", 91)] }],
    ["an adapter both kept and dropped", { dropped: [{ adapter: "ats", role: "ENSEMBLE_ATS", status: "dropped", duration_ms: 1, reason: "timeout" }] }],
    ["an adapter both discarded and dropped", { ...NO_SURVIVOR, dropped: [{ adapter: "ats", role: "ENSEMBLE_ATS", status: "dropped", duration_ms: 1, reason: "timeout" }] }],
    ["gate codes that are absent", { ...NO_SURVIVOR, discarded: [{ ...NO_SURVIVOR.discarded?.[0], failures: [{ gate: "tone" }] }] }],
    ["gate codes that are not text", { ...NO_SURVIVOR, discarded: [{ ...NO_SURVIVOR.discarded?.[0], failures: [{ gate: "tone", codes: [3] }] }] }],
    ["an unknown role", { survivors: [{ ...kept("ats", 82), role: "POET" }, kept("recruiter", 91), kept("balanced", 70)] }],
  ])("rejects %s", (_, changes) => {
    expect(isEnsembleRunView({ ...run(), ...changes })).toBe(false);
  });

  it.each([
    ["an ok run", run()],
    ["a degraded run", DEGRADED],
    ["a Judge-unavailable run", JUDGE_UNAVAILABLE],
    ["a run without survivor", NO_SURVIVOR],
  ])("accepts %s", (_, view) => {
    expect(isEnsembleRunView(view)).toBe(true);
  });

  it("accepts a run whose discarded list is absent, and slots it", () => {
    const { discarded: _discarded, ...rest } = DEGRADED;
    const view = { ...rest, dropped: [...DEGRADED.dropped, { adapter: "ats", role: "ENSEMBLE_ATS", status: "dropped", duration_ms: 1, reason: "timeout" }] };

    expect(isEnsembleRunView(view)).toBe(true);
    expect(candidateSlots(view as EnsembleRunView).map((slot) => slot.outcome)).toEqual(["dropped", "kept", "dropped"]);
  });
});
