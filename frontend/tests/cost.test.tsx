import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import type { CostReading, MeterState } from "../src/api/cost";
import { COST_CAP_EXCEEDED, type Fetcher, readInit, requestData } from "../src/api/http";
import type { WatcherRun } from "../src/api/watcher";
import { COST_REFRESH_MS, type CostApi } from "../src/cost/useCostMeter";
import type { MorningApi } from "../src/offers/useMorningList";
import { deferred, type Deferred, fakeSettings, osColourScheme, quietMorning, greenOnboarding } from "./support";

const CAP = 10_000_000;

function reading(spent: number, state: MeterState = "ok"): CostReading {
  return { month: "2026-09", spent_micro_eur: spent, cap_micro_eur: CAP, state };
}

interface FakeCost extends CostApi {
  reads: number;
  answers: (CostReading | Error)[];
}

/** Answers each read with the next queued answer; the last one repeats. */
function fakeCost(...answers: (CostReading | Error)[]): FakeCost {
  const cost: FakeCost = {
    reads: 0,
    answers,
    read: () => {
      cost.reads += 1;
      const next = cost.answers.length > 1 ? cost.answers.shift() : cost.answers[0];
      if (next === undefined || next instanceof Error) {
        return Promise.reject(next ?? new Error("no answer"));
      }
      return Promise.resolve(next);
    },
  };
  return cost;
}

const REFUSAL: Fetcher = () =>
  Promise.resolve(
    new Response(
      JSON.stringify({
        ok: false,
        data: null,
        error: { code: COST_CAP_EXCEEDED, message: "the monthly cost cap would be exceeded" },
        meta: {},
      }),
      { status: 503, headers: { "Content-Type": "application/json" } },
    ),
  );

/** Send one request through the shared HTTP layer that the cost cap refuses. */
async function refuse(): Promise<void> {
  await act(async () => {
    await requestData(REFUSAL, "/api/offers/41/package", readInit()).catch(() => undefined);
  });
}

function renderApp(cost: CostApi, morning: MorningApi = quietMorning()) {
  osColourScheme(false);
  return render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morning} cost={cost} />);
}

function chip(): HTMLElement {
  return within(screen.getByRole("banner")).getByRole("group");
}

let visibility: DocumentVisibilityState = "visible";
Object.defineProperty(document, "visibilityState", {
  configurable: true,
  get: () => visibility,
});

afterEach(() => {
  vi.useRealTimers();
  visibility = "visible";
});

describe("the cost meter chip", () => {
  it("reads the month's spend over the cap, last on the masthead", async () => {
    renderApp(fakeCost(reading(2_340_000)));

    await waitFor(() => expect(chip()).toHaveTextContent("Cost meter · €2.34 / €10.00 · month"));
    expect(chip()).toHaveAccessibleName("€2.34 of €10.00 this month");
    expect(chip()).toHaveClass("font-mono", "text-masthead-meta", "bg-transparent", "px-2", "py-1");
    expect(chip()).toHaveClass("text-state-cost-ok");
    expect(chip().parentElement?.lastElementChild).toBe(chip());
    expect(within(chip()).getByText("€2.34").tagName).toBe("B");
  });

  it("is a plain element, not a control", async () => {
    renderApp(fakeCost(reading(0)));

    await waitFor(() => expect(chip()).toHaveTextContent("€0.00 / €10.00"));
    expect(within(screen.getByRole("banner")).queryByRole("button", { name: /cost/i })).toBeNull();
    expect(chip()).not.toHaveAttribute("tabindex");
  });

  it.each([
    ["ok", 0, "text-state-cost-ok", "€0.00 of €10.00 this month"],
    ["approaching", 7_000_000, "text-state-cost-warn", "€7.00 of €10.00 this month, approaching the cap"],
    ["at_cap", 10_000_000, "text-state-cost-over", "€10.00 of €10.00 this month, cap reached"],
    ["blocked", 9_990_000, "text-state-cost-over", "€9.99 of €10.00 this month, hosted model calls paused"],
  ] as const)("shows the %s state from the server", async (state, spent, colour, name) => {
    renderApp(fakeCost(reading(spent, state)));

    await waitFor(() => expect(chip()).toHaveAttribute("data-state", state));
    expect(chip()).toHaveClass(colour);
    expect(chip()).toHaveAccessibleName(name);
    const numerator = chip().querySelector("b");
    if (state === "blocked") expect(numerator).toHaveClass("line-through");
    else expect(numerator).not.toHaveClass("line-through");
  });

  it("uses no transition on its state change", async () => {
    renderApp(fakeCost(reading(0)));

    await waitFor(() => expect(chip()).toHaveAttribute("data-state", "ok"));
    expect(chip().className).not.toMatch(/transition|duration|animate/);
  });

  it("reads — / — before any value, and shows no error when the read fails", async () => {
    const cost = fakeCost(new Error("the app did not answer"));
    renderApp(cost);

    await waitFor(() => expect(cost.reads).toBe(1));
    expect(chip()).toHaveTextContent("Cost meter · — / — · month");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("the refresh", () => {
  async function mounted(cost: FakeCost, morning?: MorningApi) {
    vi.useFakeTimers();
    renderApp(cost, morning);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
  }

  it("reads on load, then every 60 s while visible, never faster", async () => {
    const cost = fakeCost(reading(1_000_000), reading(2_000_000));
    await mounted(cost);
    expect(cost.reads).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(COST_REFRESH_MS - 1);
    });
    expect(cost.reads).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });

    expect(cost.reads).toBe(2);
    expect(chip()).toHaveTextContent("€2.00 / €10.00");
  });

  it("skips the ticks while the document is hidden", async () => {
    const cost = fakeCost(reading(1_000_000));
    await mounted(cost);

    visibility = "hidden";
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COST_REFRESH_MS * 3);
    });
    expect(cost.reads).toBe(1);
    visibility = "visible";
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COST_REFRESH_MS);
    });

    expect(cost.reads).toBe(2);
  });

  it("reads again when the window regains focus", async () => {
    const cost = fakeCost(reading(1_000_000));
    await mounted(cost);

    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(cost.reads).toBe(2);
  });

  it("applies only the latest read's answer: an earlier one settling later is ignored", async () => {
    const late = deferred<CostReading>();
    let reads = 0;
    const cost: CostApi = {
      read: () => {
        reads += 1;
        if (reads === 1) return Promise.resolve(reading(1_000_000));
        if (reads === 2) return late.promise;
        return Promise.resolve(reading(4_000_000));
      },
    };
    vi.useFakeTimers();
    renderApp(cost);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    await act(async () => {
      window.dispatchEvent(new FocusEvent("focus")); // read 2: held
      window.dispatchEvent(new FocusEvent("focus")); // read 3: answers at once
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(chip()).toHaveTextContent("€4.00 / €10.00");

    await act(async () => {
      late.resolve(reading(9_000_000));
      await late.promise;
    });

    expect(reads).toBe(3);
    expect(chip()).toHaveTextContent("€4.00 / €10.00");
  });

  it("keeps the last value when a later read fails", async () => {
    const cost = fakeCost(reading(3_000_000), new Error("down"));
    await mounted(cost);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(COST_REFRESH_MS);
    });

    expect(cost.reads).toBe(2);
    expect(chip()).toHaveTextContent("Cost meter · €3.00 / €10.00 · month");
  });

  it("reads again right after a manual Watcher run settles", async () => {
    const cost = fakeCost(reading(1_000_000));
    const run: Deferred<WatcherRun> = deferred();
    const morning = { ...quietMorning(), run: () => run.promise };
    await mounted(cost, morning);

    await act(async () => {
      screen.getByRole("button", { name: /run the watcher/i }).click();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(cost.reads).toBe(1);
    await act(async () => {
      run.reject(new Error("the app did not answer"));
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(cost.reads).toBe(2);
  });

  it("reads again right after a request is refused by the cap", async () => {
    const cost = fakeCost(reading(9_990_000), reading(9_990_000, "blocked"));
    await mounted(cost);

    await refuse();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(cost.reads).toBe(2);
    expect(chip()).toHaveAttribute("data-state", "blocked");
  });
});

describe("the cost cap modal", () => {
  async function refusedApp() {
    const cost = fakeCost(reading(9_990_000, "blocked"));
    renderApp(cost);
    await waitFor(() => expect(chip()).toHaveAttribute("data-state", "blocked"));
    return cost;
  }

  it("is closed until a request is refused by the cap", async () => {
    await refusedApp();

    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens on a refusal with the latest amounts and the config-file remedy", async () => {
    await refusedApp();

    await refuse();

    const dialog = await screen.findByRole("dialog", { name: "Cost cap reached" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAccessibleDescription(/This month's spend is €9\.99 of €10\.00\./);
    expect(dialog).toHaveTextContent(
      "This month's spend is €9.99 of €10.00. The next hosted model call would go over the " +
        "cap, so hosted calls are paused. Local models, discovery and the dashboard keep " +
        "working. To raise the cap, edit monthly_cap_eur in propulse/config/pricing.toml, then " +
        "restart ProPulse with uv run python -m companion start.",
    );
    expect(within(dialog).getAllByRole("button").map((b) => b.textContent)).toEqual(["Dismiss"]);
    expect(dialog).toHaveClass("border-2", "border-accent-signal", "bg-surface-base", "p-6");
    expect(dialog).toHaveClass("max-w-[var(--spacing-modal)]", "text-body-prose");
  });

  it("has no overlay or dimming behind it", async () => {
    await refusedApp();
    await refuse();

    const dialog = await screen.findByRole("dialog");
    expect(dialog.parentElement?.children).toHaveLength(2);
    expect(document.querySelectorAll("[class*='backdrop'], [class*='bg-opacity']")).toHaveLength(0);
  });

  it("does not stack a second modal on a second refusal", async () => {
    await refusedApp();
    await refuse();
    await screen.findByRole("dialog");

    await refuse();

    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("takes focus, keeps Tab inside, and Esc returns focus to where it was", async () => {
    const user = userEvent.setup();
    await refusedApp();
    const origin = screen.getByRole("button", { name: /run the watcher/i });
    origin.focus();

    await refuse();

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveFocus();
    const dismiss = within(dialog).getByRole("button", { name: "Dismiss" });
    await user.tab();
    expect(dismiss).toHaveFocus();
    await user.tab();
    expect(dismiss).toHaveFocus();
    await user.tab({ shift: true });
    expect(dismiss).toHaveFocus();

    await user.keyboard("{Escape}");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(origin).toHaveFocus();
  });

  it("takes focus back when a click moves it outside", async () => {
    const user = userEvent.setup();
    await refusedApp();
    await refuse();
    const dialog = await screen.findByRole("dialog");

    await user.click(screen.getByRole("button", { name: /run the watcher/i }));
    expect(dialog).toHaveFocus();
    await user.tab();

    expect(within(dialog).getByRole("button", { name: "Dismiss" })).toHaveFocus();
  });

  it("closes on Dismiss, and the dashboard keeps working", async () => {
    const user = userEvent.setup();
    const cost = await refusedApp();
    await refuse();
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByRole("button", { name: "Dismiss" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Daylight — switch to Lamplight" }));
    expect(screen.getByRole("button", { name: "Lamplight — switch to Daylight" })).toBeInTheDocument();
    expect(cost.reads).toBeGreaterThanOrEqual(2);
  });

  it("reads — of — when no amount was ever read", async () => {
    const cost = fakeCost(new Error("down"));
    renderApp(cost);
    await waitFor(() => expect(cost.reads).toBe(1));

    await refuse();

    expect(await screen.findByRole("dialog")).toHaveTextContent("This month's spend is — of —.");
  });
});
