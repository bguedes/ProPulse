/**
 * Story 4.6: the user re-runs the Ensemble from the deliberation overlay. `Re-run Ensemble` sits in
 * the overlay's header; its accessible name states the estimate read when the overlay opened
 * (free on local models, euros against what is left of the cap, or unavailable). While the
 * re-run runs, the control is disabled and busy, the cards are dimmed and a polite line says so;
 * the new run then replaces the old. A busy Offer, the cost cap or a failure keeps the previous
 * run with the error banner; the cost cap's refusal is announced to the cost cap modal.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  type CandidateView,
  ENSEMBLE_BUSY,
  type EnsembleAdapter,
  type EnsembleApi,
  type EnsembleEstimateView,
  type EnsembleRunView,
  ensemblePath,
  estimateEnsemble,
  estimateEnsemblePath,
  isEnsembleEstimateView,
  RERUN_TIMEOUT_MS,
  rerunEnsemble,
} from "../src/api/ensemble";
import { ApiRequestError, COST_CAP_EXCEEDED, type Fetcher, onCostCapRefusal } from "../src/api/http";
import type { EventSourceLike, GenerationApi } from "../src/api/jobs";
import { ApplicationBrief } from "../src/components/ApplicationBrief";
import { rerunName } from "../src/copy/ensemble";
import { ToastProvider } from "../src/toast/ToastProvider";
import { briefOf, offer } from "./morning-support";
import { deferred } from "./support";

const OLD_ID = "01900000-0000-7000-8000-00000000e461";
const NEW_ID = "01900000-0000-7000-8000-00000000e462";

function kept(adapter: EnsembleAdapter, score: number): CandidateView {
  const roles = { ats: "ENSEMBLE_ATS", recruiter: "ENSEMBLE_RECRUITER", balanced: "ENSEMBLE_BALANCED" } as const;
  return {
    adapter,
    role: roles[adapter],
    status: "kept",
    duration_ms: 1200,
    gate_duration_ms: 40,
    sections: ["summary"],
    missing_keywords: [],
    keyword_recall: score,
    narrative_coherence: score,
    tone_alignment: score,
    section_header_regularity: 86,
    factual_preservation: "enforced",
    verdict: `${adapter} verdict.`,
  };
}

const OLD_RUN: EnsembleRunView = {
  display_no: 5,
  run_id: OLD_ID,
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
};

const NEW_RUN: EnsembleRunView = {
  ...OLD_RUN,
  run_id: NEW_ID,
  winner: "recruiter",
  judge_winner: "recruiter",
  rationale: "The recruiter draft reads best.",
  judge_order: ["recruiter", "balanced", "ats"],
};

const NO_SURVIVOR: EnsembleRunView = {
  ...OLD_RUN,
  run_id: NEW_ID,
  status: "no_survivor",
  reason: "every adapter dropped",
  winner: null,
  judge_winner: null,
  rationale: null,
  judge_order: [],
  survivors: [],
  dropped: (["ats", "recruiter", "balanced"] as const).map((adapter) => ({
    adapter,
    role: kept(adapter, 0).role,
    status: "dropped" as const,
    duration_ms: 1,
    reason: "LlmUnavailable",
  })),
};

/** An estimate; `local` when every model chain is local (a projection of 0 by default). */
function estimateOf(projected: number, spent = 0, cap = 10_000_000, local = projected === 0): EnsembleEstimateView {
  return {
    display_no: 5,
    projected_micro_eur: projected,
    spent_micro_eur: spent,
    cap_micro_eur: cap,
    remaining_micro_eur: Math.max(0, cap - spent),
    breaches_cap: projected > 0 && spent + projected > cap,
    local,
  };
}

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

function renderBrief(api: EnsembleApi, onGenerated = vi.fn()): void {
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
        onGenerated={onGenerated}
        navigate={vi.fn()}
        ensembleApi={api}
      />
    </ToastProvider>,
  );
}

function overlay(): HTMLElement {
  return screen.getByRole("complementary", { name: "Judge deliberation" });
}

function rerunButton(): HTMLElement {
  return within(overlay()).getByRole("button", { name: /^Re-run Ensemble/ });
}

async function openOverlay(): Promise<void> {
  await userEvent.keyboard("e");
  await screen.findByRole("article", { name: "Human reader" });
}

function rationale(): string | null {
  return overlay().querySelector("[data-part='rationale']")?.textContent ?? null;
}

describe("the re-run control's name", () => {
  it("says free on local models", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.resolve(NEW_RUN),
    });
    await openOverlay();

    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, estimated free (local models)"),
    );
    expect(rerunButton()).toHaveTextContent("Re-run Ensemble");
    expect(rerunButton()).toHaveAttribute("data-part", "rerun-ensemble");
    expect(rerunButton()).not.toHaveAttribute("aria-keyshortcuts");
  });

  it("states a hosted Judge's projection against what is left this month", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(40_000, 1_800_000, 10_000_000)),
      rerun: () => Promise.resolve(NEW_RUN),
    });
    await openOverlay();

    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName(
        "Re-run Ensemble, up to €0.04 of €8.20 left this month",
      ),
    );
  });

  it("says the projection is over what is left when it would breach the cap", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(900_000, 9_500_000, 10_000_000)),
      rerun: () => Promise.resolve(NEW_RUN),
    });
    await openOverlay();

    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, up to €0.90, over the €0.50 left this month"),
    );
  });

  it("never says free while a chain reaches a hosted model", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0, 0, 10_000_000, false)),
      rerun: () => Promise.resolve(NEW_RUN),
    });
    await openOverlay();

    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, up to €0.00 of €10.00 left this month"),
    );
  });

  it("stays usable when the estimate fails, saying it is unavailable", async () => {
    const rerun = vi.fn(() => Promise.resolve(NEW_RUN));
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed")),
      rerun,
    });
    await openOverlay();

    await waitFor(() => expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, cost estimate unavailable"));
    expect(rerunButton()).toBeEnabled();
    await userEvent.click(rerunButton());
    expect(rerun).toHaveBeenCalledWith(5);
  });

  it("reads the estimate when the overlay opens, not before", async () => {
    const estimate = vi.fn(() => Promise.resolve(estimateOf(0)));
    renderBrief({ latest: () => Promise.resolve(OLD_RUN), estimate, rerun: () => Promise.resolve(NEW_RUN) });
    expect(estimate).not.toHaveBeenCalled();

    await openOverlay();

    expect(estimate).toHaveBeenCalledWith(5);
  });

  it("is not offered when the API cannot re-run", async () => {
    renderBrief({ latest: () => Promise.resolve(OLD_RUN) });
    await openOverlay();

    expect(within(overlay()).queryByRole("button", { name: /Re-run Ensemble/ })).not.toBeInTheDocument();
  });

  it("is reached with Tab from the overlay's heading", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.resolve(NEW_RUN),
    });
    await openOverlay();
    await waitFor(() => expect(within(overlay()).getByRole("heading", { name: "Judge deliberation" })).toHaveFocus());

    await userEvent.tab();

    expect(rerunButton()).toHaveFocus();
  });

  it("spells each estimate state", () => {
    expect(rerunName(null, true)).toBe("Re-run Ensemble, estimating the cost");
    expect(rerunName(null)).toBe("Re-run Ensemble, cost estimate unavailable");
    expect(rerunName({ projectedMicroEur: 0, remainingMicroEur: 0, local: true, breachesCap: false })).toBe(
      "Re-run Ensemble, estimated free (local models)",
    );
  });
});

describe("re-running", () => {
  it("reads the estimate again after a re-run, so the name follows the month's spend", async () => {
    const estimate = vi
      .fn()
      .mockResolvedValueOnce(estimateOf(40_000, 1_800_000, 10_000_000, false))
      .mockResolvedValueOnce(estimateOf(40_000, 1_840_000, 10_000_000, false));
    renderBrief({ latest: () => Promise.resolve(OLD_RUN), estimate, rerun: () => Promise.resolve(NEW_RUN) });
    await openOverlay();
    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, up to €0.04 of €8.20 left this month"),
    );

    await userEvent.click(rerunButton());

    await waitFor(() =>
      expect(rerunButton()).toHaveAccessibleName("Re-run Ensemble, up to €0.04 of €8.16 left this month"),
    );
    expect(estimate).toHaveBeenCalledTimes(2);
  });

  it("reads the estimate again after a failed re-run too", async () => {
    const estimate = vi.fn(() => Promise.resolve(estimateOf(0)));
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate,
      rerun: () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed")),
    });
    await openOverlay();

    await userEvent.click(rerunButton());

    await within(overlay()).findByRole("alert");
    expect(estimate).toHaveBeenCalledTimes(2);
  });

  it("shows no stale banner when the overlay is opened again", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.reject(new ApiRequestError("store_unavailable", "the store failed")),
    });
    await openOverlay();
    await userEvent.click(rerunButton());
    await within(overlay()).findByRole("alert");

    await userEvent.keyboard("{Escape}");
    await openOverlay();

    expect(within(overlay()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the latest stored run when the answer timed out but the re-run finished", async () => {
    const latest = vi.fn().mockResolvedValueOnce(OLD_RUN).mockResolvedValueOnce(NEW_RUN);
    renderBrief({
      latest,
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.reject(new ApiRequestError("timeout", "the app did not answer in time")),
    });
    await openOverlay();

    await userEvent.click(rerunButton());

    await waitFor(() => expect(rationale()).toBe("Judge's rationale: The recruiter draft reads best."));
    expect(latest).toHaveBeenCalledTimes(2);
    expect(within(overlay()).queryByRole("alert")).not.toBeInTheDocument();
    expect(rerunButton()).toBeEnabled();
  });

  it("says the re-run is not confirmed when the app was unreachable and no new run is stored", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.reject(new ApiRequestError("unreachable", "the app did not answer")),
    });
    await openOverlay();

    await userEvent.click(rerunButton());

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent(
      "Ensemble re-run not confirmed: the app did not answer. The run shown is the latest stored.",
    );
    expect(within(banner).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(rationale()).toBe("Judge's rationale: The ATS draft carries every keyword.");
  });

  it("shows the generating state, then repopulates with the new run and reads the Brief again", async () => {
    const pending = deferred<EnsembleRunView>();
    const reload = vi.fn();
    renderBrief(
      {
        latest: () => Promise.resolve(OLD_RUN),
        estimate: () => Promise.resolve(estimateOf(0)),
        rerun: () => pending.promise,
      },
      reload,
    );
    await openOverlay();
    expect(rationale()).toBe("Judge's rationale: The ATS draft carries every keyword.");

    await userEvent.click(rerunButton());

    expect(rerunButton()).toBeDisabled();
    expect(rerunButton()).toHaveAttribute("aria-busy", "true");
    const status = overlay().querySelector("[data-part='rerun-status']");
    expect(status).toHaveAttribute("aria-live", "polite");
    expect(status).toHaveTextContent("Re-running the Ensemble… this can take several minutes.");
    expect(overlay().querySelector("[data-part='candidates']")).toHaveAttribute("aria-busy", "true");
    // The previous candidates stay on screen, offering no choice meanwhile.
    expect(rationale()).toBe("Judge's rationale: The ATS draft carries every keyword.");
    expect(within(overlay()).queryByRole("button", { name: /^Choose/ })).not.toBeInTheDocument();

    await act(async () => pending.resolve(NEW_RUN));

    await waitFor(() => expect(rationale()).toBe("Judge's rationale: The recruiter draft reads best."));
    expect(rerunButton()).toBeEnabled();
    expect(rerunButton()).not.toHaveAttribute("aria-busy");
    expect(status).toHaveTextContent("");
    expect(overlay().querySelector("[data-part='candidates']")).not.toHaveAttribute("aria-busy");
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("sends one re-run at a time", async () => {
    const pending = deferred<EnsembleRunView>();
    const rerun = vi.fn(() => pending.promise);
    renderBrief({ latest: () => Promise.resolve(OLD_RUN), estimate: () => Promise.resolve(estimateOf(0)), rerun });
    await openOverlay();

    await userEvent.click(rerunButton());
    await userEvent.click(rerunButton());

    expect(rerun).toHaveBeenCalledTimes(1);
    await act(async () => pending.resolve(NEW_RUN));
  });

  it("shows a stored run without a survivor", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(0)),
      rerun: () => Promise.resolve(NO_SURVIVOR),
    });
    await openOverlay();

    await userEvent.click(rerunButton());

    await waitFor(() =>
      expect(within(overlay()).getByText("No winner: no candidate passed the gates.")).toBeInTheDocument(),
    );
  });

  it("keeps the previous run on a busy Offer, the banner naming why, with a retry", async () => {
    const rerun = vi
      .fn()
      .mockRejectedValueOnce(new ApiRequestError(ENSEMBLE_BUSY, "the Ensemble is already running on Offer #5"))
      .mockResolvedValueOnce(NEW_RUN);
    renderBrief({ latest: () => Promise.resolve(OLD_RUN), estimate: () => Promise.resolve(estimateOf(0)), rerun });
    await openOverlay();

    await userEvent.click(rerunButton());

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent("Ensemble not re-run: the Ensemble is already running on Offer #5");
    expect(rationale()).toBe("Judge's rationale: The ATS draft carries every keyword.");
    await userEvent.click(within(banner).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(rationale()).toBe("Judge's rationale: The recruiter draft reads best."));
    expect(within(overlay()).queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the previous run on the cost cap, with no retry", async () => {
    renderBrief({
      latest: () => Promise.resolve(OLD_RUN),
      estimate: () => Promise.resolve(estimateOf(9_000_000, 2_000_000, 10_000_000)),
      rerun: () => Promise.reject(new ApiRequestError(COST_CAP_EXCEEDED, "the monthly cost cap would be exceeded")),
    });
    await openOverlay();

    await userEvent.click(rerunButton());

    const banner = await within(overlay()).findByRole("alert");
    expect(banner).toHaveTextContent("Ensemble not re-run: the monthly cost cap would be exceeded");
    expect(within(banner).queryByRole("button")).not.toBeInTheDocument();
    expect(rationale()).toBe("Judge's rationale: The ATS draft carries every keyword.");
    expect(rerunButton()).toBeEnabled();
  });
});

type Sent = { input: string; init: RequestInit | undefined };

function answering(status: number, body: unknown): { fetcher: Fetcher; sent: Sent[] } {
  const sent: Sent[] = [];
  const fetcher: Fetcher = (input, init) => {
    sent.push({ input: String(input), init });
    return Promise.resolve(new Response(JSON.stringify(body), { status }));
  };
  return { fetcher, sent };
}

const OK = { ok: true, error: null, meta: {} };

describe("the re-run's requests", () => {
  it("reads the estimate with a GET and checks it", async () => {
    const { fetcher, sent } = answering(200, { ...OK, data: estimateOf(40_000) });

    expect(await estimateEnsemble(5, fetcher)).toEqual(estimateOf(40_000));
    expect(sent[0]?.input).toBe("/api/offers/5/ensemble/estimate");
    expect(sent[0]?.init?.method).toBe("GET");
    expect(estimateEnsemblePath(7)).toBe("/api/offers/7/ensemble/estimate");
    expect(isEnsembleEstimateView({ ...estimateOf(0), remaining_micro_eur: -1 })).toBe(false);
    expect(isEnsembleEstimateView({ ...estimateOf(0), remaining_micro_eur: 20_000_000 })).toBe(false);
    expect(isEnsembleEstimateView({ ...estimateOf(0), breaches_cap: "no" })).toBe(false);
    expect(isEnsembleEstimateView({ ...estimateOf(0), local: "yes" })).toBe(false);
    await expect(
      estimateEnsemble(5, answering(200, { ...OK, data: { ...estimateOf(0), display_no: 6 } }).fetcher),
    ).rejects.toMatchObject({ code: "unreadable" });
    await expect(estimateEnsemble(5, answering(200, { ...OK, data: { display_no: 5 } }).fetcher)).rejects.toMatchObject(
      { code: "unreadable" },
    );
  });

  it("re-runs with a forced POST from the app and checks the new run", async () => {
    const { fetcher, sent } = answering(200, { ...OK, data: NEW_RUN });

    expect(await rerunEnsemble(5, fetcher)).toEqual(NEW_RUN);
    expect(sent[0]?.input).toBe(ensemblePath(5));
    expect(sent[0]?.init?.method).toBe("POST");
    expect(sent[0]?.init?.headers).toMatchObject({ "X-ProPulse-Client": "app" });
    expect(JSON.parse(String(sent[0]?.init?.body))).toEqual({ force: true });
    expect(RERUN_TIMEOUT_MS).toBeGreaterThanOrEqual(10 * 60_000);
    await expect(rerunEnsemble(5, answering(200, { ...OK, data: { run_id: 1 } }).fetcher)).rejects.toMatchObject({
      code: "unreadable",
    });
  });

  it("waits the whole re-run timeout, not the default 30 s, before giving up", async () => {
    vi.useFakeTimers();
    try {
      const sent: Sent[] = [];
      const fetcher: Fetcher = (input, init) => {
        sent.push({ input: String(input), init });
        return new Promise<Response>(() => undefined); // the app never answers
      };
      let settled: unknown = "pending";
      const request = rerunEnsemble(5, fetcher).then(
        () => (settled = "answered"),
        (err: unknown) => (settled = err),
      );

      await vi.advanceTimersByTimeAsync(30_001);
      expect(settled).toBe("pending");
      expect(sent[0]?.init?.signal?.aborted).toBe(false);

      await vi.advanceTimersByTimeAsync(RERUN_TIMEOUT_MS - 30_001);
      await request;
      expect(settled).toMatchObject({ code: "timeout" });
      expect(sent[0]?.init?.signal?.aborted).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("announces a cost cap refusal to the cost cap modal's listeners", async () => {
    const heard: string[] = [];
    const stop = onCostCapRefusal((error) => heard.push(error.code));
    const refusal = { ok: false, data: null, error: { code: COST_CAP_EXCEEDED, message: "cap" }, meta: {} };

    await expect(rerunEnsemble(5, answering(503, refusal).fetcher)).rejects.toMatchObject({ code: COST_CAP_EXCEEDED });
    stop();

    expect(heard).toEqual([COST_CAP_EXCEEDED]);
  });
});
