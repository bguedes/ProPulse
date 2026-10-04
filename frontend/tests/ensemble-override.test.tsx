/**
 * Story 4.5: the user overrules the Judge in the deliberation overlay. Each kept card is a button;
 * clicking it (or Enter / Space on it) records the choice with no confirm dialog, moves the
 * `SELECTED` stamp and the vermillion treatment to it, labels it `Your choice` while the Judge's
 * card keeps `Judge's pick`, and a toast confirms. Choosing the Judge's pick again returns the
 * labels to it. A refused choice is the inline error banner; nothing moves. Each kept card ends
 * with a visible `Choose` button, so its text stays selectable; a choice is offered only when the
 * Brief can be read again after it, and its outcome is said even if the overlay closed.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  APPLICATION_SUBMITTED,
  type CandidateView,
  type EnsembleAdapter,
  type EnsembleApi,
  type EnsembleRunView,
  isEnsembleRunView,
  NOT_SELECTABLE,
  OVERRIDE_INPUTS_CHANGED,
  OVERRIDE_STALE,
  overrideEnsemble,
  overrideEnsemblePath,
} from "../src/api/ensemble";
import { ApiRequestError, type Fetcher } from "../src/api/http";
import type { EventSourceLike, GenerationApi } from "../src/api/jobs";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { selectionOf } from "../src/components/EnsembleOverlay";
import { judgeOverridden, toastText } from "../src/copy/toast";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, offer } from "./morning-support";
import { deferred } from "./support";

const RUN_ID = "01900000-0000-7000-8000-00000000e451";

function kept(adapter: EnsembleAdapter, score: number, judged = true): CandidateView {
  const roles = { ats: "ENSEMBLE_ATS", recruiter: "ENSEMBLE_RECRUITER", balanced: "ENSEMBLE_BALANCED" } as const;
  return {
    adapter,
    role: roles[adapter],
    status: "kept",
    duration_ms: 1200,
    gate_duration_ms: 40,
    sections: ["summary"],
    missing_keywords: [],
    keyword_recall: judged ? score : null,
    narrative_coherence: judged ? score : null,
    tone_alignment: judged ? score : null,
    section_header_regularity: 86,
    factual_preservation: "enforced",
    verdict: judged ? `${adapter} verdict.` : null,
  };
}

/** The Judge picked ats over recruiter and balanced; no choice yet. */
function run(changes: Partial<EnsembleRunView> = {}): EnsembleRunView {
  return {
    display_no: 5,
    run_id: RUN_ID,
    created_at: "2026-10-03T08:00:00Z",
    status: "ok",
    reason: null,
    winner: "ats",
    judge_winner: "ats",
    chosen: null,
    rationale: "The ATS draft carries every keyword.",
    judge_failure: null,
    judge_order: ["ats", "recruiter", "balanced"],
    survivors: [kept("ats", 88), kept("recruiter", 85), kept("balanced", 80)],
    discarded: [],
    dropped: [],
    ...changes,
  };
}

const JUDGE_UNAVAILABLE = run({
  status: "judge_unavailable",
  reason: "judge unavailable: timeout",
  winner: null,
  judge_winner: null,
  rationale: null,
  judge_failure: "timeout",
  survivors: [kept("ats", 0, false), kept("recruiter", 0, false), kept("balanced", 0, false)],
});

const DEGRADED = run({
  status: "degraded",
  reason: "ats discarded by tone; balanced dropped: timeout",
  winner: "recruiter",
  judge_winner: "recruiter",
  judge_order: ["recruiter"],
  survivors: [kept("recruiter", 85)],
  discarded: [
    {
      adapter: "ats",
      role: "ENSEMBLE_ATS",
      status: "discarded",
      duration_ms: 900,
      gate_duration_ms: 30,
      failures: [{ gate: "tone", codes: ["em_dash"] }],
    },
  ],
  dropped: [{ adapter: "balanced", role: "ENSEMBLE_BALANCED", status: "dropped", duration_ms: 1, reason: "timeout" }],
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

type Stubbed = EnsembleApi & {
  latest: ReturnType<typeof vi.fn>;
  override: ReturnType<typeof vi.fn>;
};

/** Reads `shown`; each override answers the run with `chosen` set, or `refusal` when given. */
function stub(shown: EnsembleRunView, refusal?: Error): Stubbed {
  let current = shown;
  const latest = vi.fn((_ref: number) => Promise.resolve(current));
  const override = vi.fn((_ref: number, _runId: string, adapter: EnsembleAdapter) => {
    if (refusal !== undefined) return Promise.reject(refusal);
    current = { ...current, chosen: adapter };
    return Promise.resolve(current);
  });
  return { latest, override };
}

function renderBrief(api: EnsembleApi, onGenerated: (() => void) | null = vi.fn()): void {
  const row = offer(5, { hydration: "pasted", title: "Solution Architect", company: "Acme", job: null });
  render(
    <ToastProvider>
      <ApplicationBrief
        offer={row}
        brief={briefOf(row)}
        briefError={null}
        onReloadBrief={vi.fn()}
        dreamError={null}
        onToggleDream={vi.fn()}
        generation={idleGeneration()}
        {...(onGenerated === null ? {} : { onGenerated })}
        navigate={vi.fn()}
        ensembleApi={api}
      />
    </ToastProvider>,
  );
}

function overlay(): HTMLElement {
  return screen.getByRole("complementary", { name: "Judge deliberation" });
}

function card(name: string): HTMLElement {
  return within(overlay()).getByRole("article", { name });
}

function chooser(name: string): HTMLElement {
  return within(overlay()).getByRole("button", { name });
}

async function openOverlay(): Promise<void> {
  await userEvent.keyboard("e");
  await screen.findByRole("article", { name: "Human reader" });
}

function toast(): HTMLElement | null {
  return document.querySelector("[data-part='toast']");
}

describe("overruling the Judge", () => {
  it("restamps recruiter on a click, with no dialog: Your choice, the Judge's pick labelled, a toast", async () => {
    const api = stub(run());
    const reload = vi.fn();
    renderBrief(api, reload);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));

    await waitFor(() => expect(within(card("Human reader")).getByText("SELECTED")).toBeInTheDocument());
    expect(api.override).toHaveBeenCalledWith(5, RUN_ID, "recruiter");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    const recruiter = card("Human reader");
    expect(within(recruiter).getByText("Your choice")).toBeInTheDocument();
    expect(recruiter).toHaveClass("border-2", "border-accent-signal", "bg-surface-base");
    const ats = card("ATS signals");
    expect(within(ats).getByText("Judge's pick")).toBeInTheDocument();
    expect(within(ats).queryByText("SELECTED")).not.toBeInTheDocument();
    expect(within(ats).queryByText("Winner, picked by the Judge")).not.toBeInTheDocument();
    expect(ats).toHaveClass("border", "border-text-annotation", "bg-surface-card");
    expect(within(card("Pre-balanced")).queryByText("Judge's pick")).not.toBeInTheDocument();
    expect(toast()).toHaveTextContent("You chose recruiter over the Judge's ATS.");
    expect(chooser("Choose recruiter instead of the Judge's pick")).toHaveAttribute("aria-pressed", "true");
    expect(chooser("Choose ATS, the Judge's pick")).toHaveAttribute("aria-pressed", "false");
    expect(chooser("Choose recruiter instead of the Judge's pick")).toHaveFocus();
    expect(reload).toHaveBeenCalledTimes(1); // the Brief reads its CV again
  });

  it("returns to the Judge's pick when its card is chosen again", async () => {
    const api = stub(run());
    renderBrief(api);
    await openOverlay();
    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));
    await waitFor(() => expect(within(card("Human reader")).getByText("Your choice")).toBeInTheDocument());

    await userEvent.click(chooser("Choose ATS, the Judge's pick"));

    await waitFor(() => expect(within(card("ATS signals")).getByText("Winner, picked by the Judge")).toBeInTheDocument());
    expect(api.override).toHaveBeenLastCalledWith(5, RUN_ID, "ats");
    expect(within(card("ATS signals")).getByText("SELECTED")).toBeInTheDocument();
    expect(within(card("Human reader")).queryByText("Your choice")).not.toBeInTheDocument();
    expect(within(card("Human reader")).queryByText("SELECTED")).not.toBeInTheDocument();
    expect(screen.queryByText("Judge's pick")).not.toBeInTheDocument();
    expect(toast()).toHaveTextContent("Back to the Judge's pick: ATS.");
  });

  it("lets a kept candidate be chosen without a Judge winner, named without the Judge's pick", async () => {
    const api = stub(JUDGE_UNAVAILABLE);
    renderBrief(api);
    await openOverlay();
    expect(within(overlay()).queryByText("SELECTED")).not.toBeInTheDocument();
    const names = within(overlay())
      .getAllByRole("button", { name: /^Choose / })
      .map((button) => button.getAttribute("aria-label"));
    expect(names).toEqual(["Choose ATS", "Choose recruiter", "Choose balanced"]);

    await userEvent.click(chooser("Choose balanced"));

    await waitFor(() => expect(within(card("Pre-balanced")).getByText("SELECTED")).toBeInTheDocument());
    expect(within(card("Pre-balanced")).getByText("Your choice")).toBeInTheDocument();
    expect(screen.queryByText("Judge's pick")).not.toBeInTheDocument();
    expect(toast()).toHaveTextContent("Override recorded");
  });

  it("offers no choice of a discarded or dropped candidate", async () => {
    renderBrief(stub(DEGRADED));
    await openOverlay();

    const buttons = within(overlay())
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label") ?? button.textContent);
    expect(buttons).toEqual(["Close", "Choose recruiter, the Judge's pick"]);
    expect(within(card("ATS signals")).queryByRole("button")).not.toBeInTheDocument();
    expect(within(card("Pre-balanced")).queryByRole("button")).not.toBeInTheDocument();
  });

  it("puts a visible Choose button in each kept card's footer, the card's text left selectable", async () => {
    renderBrief(stub(run()));
    await openOverlay();

    const recruiter = card("Human reader");
    const button = within(recruiter).getByRole("button", { name: "Choose recruiter instead of the Judge's pick" });
    expect(button).toHaveTextContent("Choose");
    expect(button.closest("[data-part='card-footer']")).not.toBeNull();
    expect(recruiter.lastElementChild).toBe(button.closest("[data-part='card-footer']"));
    const verdict = within(recruiter).getByText("recruiter verdict.");
    expect(verdict.closest("button")).toBeNull();
    expect(button.className).not.toMatch(/\babsolute\b|\binset-0\b/);
  });

  it("does nothing when the selected card is pressed again", async () => {
    const api = stub(run());
    renderBrief(api);
    await openOverlay();

    await userEvent.click(chooser("Choose ATS, the Judge's pick"));

    expect(api.override).not.toHaveBeenCalled();
    expect(toast()).toBeNull();
  });

  it("sends one choice at a time: a press while one is pending does nothing", async () => {
    const answer = deferred<EnsembleRunView>();
    const api: Stubbed = { latest: vi.fn(() => Promise.resolve(run())), override: vi.fn(() => answer.promise) };
    renderBrief(api);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));
    await userEvent.click(chooser("Choose balanced instead of the Judge's pick"));
    answer.resolve(run({ chosen: "recruiter" }));

    await waitFor(() => expect(within(card("Human reader")).getByText("Your choice")).toBeInTheDocument());
    expect(api.override).toHaveBeenCalledTimes(1);
  });

  it("answered after the overlay closed still reads the Brief again and confirms with the toast", async () => {
    const answer = deferred<EnsembleRunView>();
    const api: Stubbed = { latest: vi.fn(() => Promise.resolve(run())), override: vi.fn(() => answer.promise) };
    const reload = vi.fn();
    renderBrief(api, reload);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));
    await userEvent.keyboard("{Escape}");
    answer.resolve(run({ chosen: "recruiter" }));

    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    expect(toast()).toHaveTextContent("You chose recruiter over the Judge's ATS.");
    expect(screen.queryByRole("complementary", { name: "Judge deliberation" })).not.toBeInTheDocument();
  });

  it("refused after the overlay closed says so in the toast, with no banner left to say it", async () => {
    const answer = deferred<EnsembleRunView>();
    const api: Stubbed = { latest: vi.fn(() => Promise.resolve(run())), override: vi.fn(() => answer.promise) };
    const reload = vi.fn();
    renderBrief(api, reload);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));
    await userEvent.keyboard("{Escape}");
    answer.reject(new ApiRequestError(OVERRIDE_STALE, "the run is no longer the latest"));

    await waitFor(() => expect(toast()).toHaveTextContent("Choice not recorded: the run is no longer the latest"));
    expect(reload).not.toHaveBeenCalled();
  });

  it("offers no choice when the Brief cannot be read again after it", async () => {
    const api = stub(run());
    renderBrief(api, null);
    await openOverlay();

    expect(within(overlay()).queryByRole("button", { name: /^Choose / })).not.toBeInTheDocument();
    expect(api.override).not.toHaveBeenCalled();
  });
});

describe("a choice not recorded", () => {
  it.each([
    [OVERRIDE_STALE, "the Ensemble run shown for Offer #5 is no longer its latest: read the run again"],
    [NOT_SELECTABLE, "the balanced candidate was not kept in this run"],
    [APPLICATION_SUBMITTED, "the Application of Offer #5 is already marked submitted"],
  ])("shows %s as the error banner and moves nothing; its action reads the run again", async (code, message) => {
    const api = stub(run(), new ApiRequestError(code, message));
    renderBrief(api);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent(`Choice not recorded: ${message}`);
    expect(within(card("ATS signals")).getByText("SELECTED")).toBeInTheDocument();
    expect(within(card("Human reader")).queryByText("Your choice")).not.toBeInTheDocument();
    expect(toast()).toBeNull();

    await userEvent.click(within(banner).getByRole("button", { name: "Read the run again" }));

    await screen.findByRole("article", { name: "Human reader" });
    expect(api.latest).toHaveBeenCalledTimes(2);
    expect(within(overlay()).queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("changed inputs", () => {
  it("names the new run to make, never only a retry", async () => {
    const api = stub(run(), new ApiRequestError(OVERRIDE_INPUTS_CHANGED, "server words"));
    renderBrief(api);
    await openOverlay();

    await userEvent.click(chooser("Choose recruiter instead of the Judge's pick"));

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Choice not recorded: the Offer, its Score or the CV changed since this run: re-run the Ensemble with uv run python -m companion offer ensemble 5",
    );
  });
});

describe("the keyboard path", () => {
  it("reaches the cards with Tab and chooses with Enter or Space, focus staying on the chosen card", async () => {
    const api = stub(run());
    renderBrief(api);
    await openOverlay();
    chooser("Choose ATS, the Judge's pick").focus();

    await userEvent.tab();
    expect(chooser("Choose recruiter instead of the Judge's pick")).toHaveFocus();
    await userEvent.keyboard("{Enter}");

    await waitFor(() => expect(within(card("Human reader")).getByText("Your choice")).toBeInTheDocument());
    expect(chooser("Choose recruiter instead of the Judge's pick")).toHaveFocus();

    await userEvent.tab();
    expect(chooser("Choose balanced instead of the Judge's pick")).toHaveFocus();
    await userEvent.keyboard(" ");

    await waitFor(() => expect(within(card("Pre-balanced")).getByText("Your choice")).toBeInTheDocument());
    expect(api.override).toHaveBeenLastCalledWith(5, RUN_ID, "balanced");
    expect(chooser("Choose balanced instead of the Judge's pick")).toHaveFocus();
  });
});

describe("a choice already recorded", () => {
  it("shows the live choice the server reports when the run is read", async () => {
    renderBrief(stub(run({ chosen: "recruiter" })));
    await openOverlay();

    expect(within(card("Human reader")).getByText("SELECTED")).toBeInTheDocument();
    expect(within(card("Human reader")).getByText("Your choice")).toBeInTheDocument();
    expect(within(card("ATS signals")).getByText("Judge's pick")).toBeInTheDocument();
  });

  it("shows the Judge's pick when the server reports no live choice (the choice no longer current)", async () => {
    renderBrief(stub(run({ chosen: null })));
    await openOverlay();

    expect(within(card("ATS signals")).getByText("Winner, picked by the Judge")).toBeInTheDocument();
    expect(screen.queryByText("Your choice")).not.toBeInTheDocument();
  });

  it("is read-only without the override call: no card has a button", async () => {
    const latest = vi.fn(() => Promise.resolve(run()));
    renderBrief({ latest });
    await openOverlay();

    expect(within(overlay()).getAllByRole("button").map((button) => button.textContent)).toEqual(["Close"]);
  });

  it("derives the selection from the Judge's pick and the live choice", () => {
    expect(selectionOf(run())).toEqual({ judge: "ats", selected: "ats", overruled: false });
    expect(selectionOf(run({ chosen: "recruiter" }))).toEqual({ judge: "ats", selected: "recruiter", overruled: true });
    expect(selectionOf(run({ chosen: "ats" }))).toEqual({ judge: "ats", selected: "ats", overruled: false });
    expect(selectionOf(JUDGE_UNAVAILABLE)).toEqual({ judge: null, selected: null, overruled: false });
    expect(selectionOf({ ...JUDGE_UNAVAILABLE, chosen: "balanced" })).toEqual({
      judge: null,
      selected: "balanced",
      overruled: true,
    });
  });
});

describe("the override request", () => {
  function json(status: number, body: unknown): Response {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }

  it("POSTs the run and the adapter with the app's header, and checks the answer", async () => {
    const answered = run({ chosen: "recruiter" });
    const fetcher = vi.fn<Fetcher>(() => Promise.resolve(json(200, { ok: true, data: answered, error: null, meta: {} })));

    await expect(overrideEnsemble(5, RUN_ID, "recruiter", fetcher)).resolves.toEqual(answered);

    expect(overrideEnsemblePath(5)).toBe("/api/offers/5/ensemble/override");
    const [path, init] = fetcher.mock.calls[0] ?? [];
    expect(path).toBe("/api/offers/5/ensemble/override");
    expect(init?.method).toBe("POST");
    expect(init?.headers).toMatchObject({ "X-ProPulse-Client": "app", "Content-Type": "application/json" });
    expect(JSON.parse(String(init?.body))).toEqual({ run_id: RUN_ID, adapter: "recruiter" });
  });

  it.each([
    ["another run", run({ run_id: "01900000-0000-7000-8000-00000000ffff", chosen: "recruiter" })],
    ["another choice", run({ chosen: "balanced" })],
    ["no choice", run()],
  ])("refuses an answer naming %s", async (_, answered) => {
    const fetcher: Fetcher = () => Promise.resolve(json(200, { ok: true, data: answered, error: null, meta: {} }));

    await expect(overrideEnsemble(5, RUN_ID, "recruiter", fetcher)).rejects.toMatchObject({ code: "unreadable" });
  });

  it("answers a stale run as a refusal with its code", async () => {
    const body = { ok: false, data: null, error: { code: OVERRIDE_STALE, message: "stale" }, meta: {} };

    await expect(overrideEnsemble(5, RUN_ID, "ats", () => Promise.resolve(json(409, body)))).rejects.toMatchObject({
      code: OVERRIDE_STALE,
    });
  });

  it.each([
    ["a choice that is not a survivor", { ...DEGRADED, chosen: "balanced" }],
    ["an unknown choice", { chosen: "poet" }],
    ["a judge_winner that is not the winner", { judge_winner: "recruiter" }],
    ["an unknown judge_winner", { judge_winner: "poet" }],
  ])("refuses a run with %s", (_, changes) => {
    expect(isEnsembleRunView({ ...run(), ...changes })).toBe(false);
  });

  it("accepts a run without the two fields, as before the override", () => {
    const { judge_winner: _judge, chosen: _chosen, ...bare } = run();

    expect(isEnsembleRunView(bare)).toBe(true);
  });
});

describe("the toast line", () => {
  it("says a return to the Judge's pick and a choice not recorded", () => {
    expect(toastText({ kind: "judge-restored", judge: "ATS" })).toBe("Back to the Judge's pick: ATS.");
    expect(toastText({ kind: "override-not-recorded", reason: "stale" })).toBe("Choice not recorded: stale");
  });

  it("names the chosen adapter and the Judge's", () => {
    expect(judgeOverridden("recruiter", "ATS")).toBe("You chose recruiter over the Judge's ATS.");
    expect(toastText({ kind: "judge-overridden", chosen: "balanced", judge: "recruiter" })).toBe(
      "You chose balanced over the Judge's recruiter.",
    );
  });
});
