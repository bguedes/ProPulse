import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { morningApi, useMorningList } from "../src/offers/useMorningList";
import { parisTime } from "../src/offers/parisTime";
import { deferred, fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, osColourScheme, greenOnboarding } from "./support";

const APP_CSS = readFileSync(resolve(__dirname, "../src/styles/app.css"), "utf8");

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(<App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />);
}

async function listbox(): Promise<HTMLElement> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  return list;
}

function ranked(): FakeApp {
  return fakeApp([
    offer(41, { score: 94, score_band: "high", is_dream: true, company: "Mistral AI" }),
    offer(40, { score: 87, score_band: "high", age_label: "6h" }),
    offer(39, { score: 71, score_band: "mid", age_label: "1d" }),
    offer(29, { score: 54, score_band: "low", age_label: "8d", is_aging: true }),
    offer(42, { age_label: "5m" }),
  ]);
}

describe("the rail", () => {
  it("lists the queue in the server's order, unscored last, under its header", async () => {
    renderApp(ranked());

    const list = await listbox();
    const rows = within(list).getAllByRole("option");
    expect(rows.map((row) => row.id)).toEqual([
      "offer-41",
      "offer-40",
      "offer-39",
      "offer-29",
      "offer-42",
    ]);
    const rail = screen.getByRole("complementary", { name: "Offer rail" });
    expect(within(rail).getByText("Watched offers")).toBeInTheDocument();
    expect(within(rail).getByText("5 · sorted by score")).toBeInTheDocument();
    expect(rows[4]).toHaveTextContent("—");
    expect(rows[4]).toHaveAccessibleName("File № 042, Company 42, Role 42, seen 5m, not scored yet");
  });

  it("shows the serial tab, the role, the meta line and the score in its band", async () => {
    renderApp(ranked());

    const row = within(await listbox()).getAllByRole("option")[0] as HTMLElement;
    const tab = row.querySelector('[data-part="tab"]');
    expect(tab).toHaveTextContent("№ 0412h");
    expect(tab?.className).toContain("text-accent-signal"); // a dream file
    expect(row).toHaveTextContent("Mistral AI");
    expect(row).toHaveTextContent("Role 41");
    expect(row.querySelector('[data-part="meta"]')).toHaveTextContent(
      "Paris · LinkedIn · dream file",
    );
    const score = row.querySelector('[data-part="score"]');
    expect(score).toHaveTextContent("94rel.");
    expect(score?.className).toContain("text-score-high");
  });

  it("colours the score from the server's band only", async () => {
    // 85 would be `high` by the thresholds; the server says `mid`, and the band wins.
    renderApp(fakeApp([offer(1, { score: 85, score_band: "mid" })]));

    const score = within(await listbox()).getAllByRole("option")[0]?.querySelector(
      '[data-part="score"]',
    );
    expect(score?.className).toContain("text-score-mid");
    expect(score?.className).not.toContain("text-score-high");
  });

  it("marks an aging row and names it in the meta line", async () => {
    renderApp(ranked());

    const aging = within(await listbox()).getAllByRole("option")[3] as HTMLElement;
    expect(aging).toHaveAttribute("data-aging");
    expect(aging.querySelector('[data-part="meta"]')).toHaveTextContent("· aging");
    expect(APP_CSS).toMatch(
      /\.offer-row\[data-aging\]\s*\{\s*opacity:\s*0\.48;\s*filter:\s*sepia\(0\.2\);\s*\}/,
    );
  });

  it("names each option with its company, role and score out of 100", async () => {
    renderApp(ranked());

    const rows = within(await listbox()).getAllByRole("option");
    expect(rows[0]).toHaveAccessibleName(
      "File № 041, Mistral AI, Role 41, seen 2h, Score 94 out of 100, dream file",
    );
    expect(rows[3]).toHaveAccessibleName(
      "File № 029, Company 29, Role 29, seen 8d, Score 54 out of 100, aging",
    );
  });

  it("draws selection and keyboard focus with different properties", () => {
    const selected = /\.offer-row\[aria-selected="true"\]::before\s*\{([^}]*)\}/.exec(APP_CSS)?.[1];
    const focus = /:focus-visible\s*\{([^}]*)\}/.exec(APP_CSS)?.[1];
    const property = (block: string | undefined) =>
      [...(block ?? "").matchAll(/([\w-]+)\s*:/g)].map((match) => match[1]);

    expect(selected).toContain("width: 3px");
    expect(selected).toContain("background-color: var(--color-accent-signal)");
    expect(property(focus)).toEqual(["outline", "outline-offset"]);
    expect(property(selected)).not.toContain("outline");
    expect(APP_CSS).toMatch(
      /\.offer-row\[aria-selected="true"\]\s*\{\s*background-color:\s*var\(--color-surface-card\);\s*\}/,
    );
    expect(APP_CSS).toMatch(/\.offer-row:hover\s*\{\s*background-color:\s*var\(--color-surface-card\);/);
  });
});

describe("the keyboard", () => {
  it("moves the active option without selecting, then Enter selects and loads the detail", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");

    await user.tab(); // the masthead's buttons first
    await user.tab();
    await user.tab();
    expect(rows[0]).toHaveFocus();
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(rows[2]).toHaveFocus();
    await user.keyboard("{End}");
    expect(rows[4]).toHaveFocus();
    await user.keyboard("{Home}");
    expect(rows[0]).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(rows[0]).toHaveFocus();
    expect(rows.every((row) => row.getAttribute("aria-selected") === "false")).toBe(true);
    expect(app.log.filter((line) => line.startsWith("GET /api/offers/"))).toEqual([]);

    await user.keyboard("{ArrowDown}{Enter}");

    expect(rows[1]).toHaveAttribute("aria-selected", "true");
    expect(rows.filter((row) => row.getAttribute("aria-selected") === "true")).toHaveLength(1);
    expect(await screen.findByRole("heading", { level: 2, name: "Role 40" })).toBeInTheDocument();
  });

  it("gives the listbox one tab stop: roving tabindex", async () => {
    renderApp(ranked());

    const rows = within(await listbox()).getAllByRole("option");
    expect(rows.map((row) => row.tabIndex)).toEqual([0, -1, -1, -1, -1]);
  });
});

describe("selection", () => {
  it("requests only the Offer's detail, and shows it in the main pane", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
    const before = app.log.length;

    await user.click(rows[0] as HTMLElement);

    const main = screen.getByRole("main");
    expect(await within(main).findByRole("heading", { level: 2 })).toHaveTextContent("Role 41");
    expect(app.log.slice(before)).toEqual(["GET /api/offers/41"]);
    expect(within(main).getByText("File № 041")).toBeInTheDocument();
    expect(within(main).getByText("Mistral AI · Paris")).toBeInTheDocument();
    expect(within(main).getByText("Relevance 94 / 100")).toBeInTheDocument();
    expect(within(main).getByText("LinkedIn")).toBeInTheDocument();
    expect(within(main).getByText("snippet only")).toBeInTheDocument();
    expect(within(main).getByText("Snippet 41.")).toBeInTheDocument();
    const url = within(main).getByRole("link", { name: "https://www.linkedin.com/jobs/view/41" });
    expect(url).toHaveAttribute("target", "_blank");
    expect(url).toHaveAttribute("rel", "noopener noreferrer");
    expect(main.querySelectorAll("a")).toHaveLength(1); // the listing URL only (story 9.1)
    expect(within(main).getByRole("button", { name: "Dream file" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("shows the rationale and the matched and missed keywords of a scored Offer", async () => {
    const app = fakeApp([
      offer(7, {
        score: 88,
        score_band: "high",
        rationale: "Matches RAG and GenAI; Paris hybrid.",
        matched: ["RAG", "GenAI"],
        missed: ["Kubernetes"],
      }),
    ]);
    const user = userEvent.setup();
    renderApp(app);

    await user.click(within(await listbox()).getAllByRole("option")[0] as HTMLElement);

    const main = screen.getByRole("main");
    expect(await within(main).findByText("Matches RAG and GenAI; Paris hybrid.")).toBeVisible();
    expect(within(main).getByText("RAG, GenAI")).toBeInTheDocument();
    expect(within(main).getByText("Kubernetes")).toBeInTheDocument();
  });
});

describe("the dream file", () => {
  it("toggles with `s` on the selected row, is stored, and survives a reload", async () => {
    const app = ranked();
    const user = userEvent.setup();
    const view = renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[1] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 40" });

    await user.keyboard("s");

    await waitFor(() =>
      expect(rows[1]?.querySelector('[data-part="meta"]')).toHaveTextContent("dream file"),
    );
    expect(rows[1]?.querySelector('[data-part="tab"]')?.className).toContain(
      "text-accent-signal",
    );
    expect(app.log).toContain("PUT /api/offers/40/dream");
    expect(app.bodies).toEqual([{ is_dream: true }]);
    expect(screen.getByRole("button", { name: "Dream file" })).toHaveTextContent("⭑ Dream file");

    view.unmount();
    renderApp(app);
    const reloaded = within(await listbox()).getAllByRole("option");
    expect(reloaded[1]?.querySelector('[data-part="meta"]')).toHaveTextContent("dream file");
  });

  it("does nothing on `s` until a row is selected", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    act(() => (rows[0] as HTMLElement).focus());

    await user.keyboard("s");

    expect(app.log.some((line) => line.startsWith("PUT"))).toBe(false);
  });

  it("toggles from the detail pane's button", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    await user.click(within(await listbox()).getAllByRole("option")[0] as HTMLElement);

    const button = await screen.findByRole("button", { name: "Dream file" });
    await user.click(button);

    await waitFor(() => expect(button).toHaveAttribute("aria-pressed", "false"));
    expect(button).toHaveTextContent("⭒ Dream file");
    expect(app.bodies).toEqual([{ is_dream: false }]);
  });

  it("reverts and names the failure inline when the save fails", async () => {
    const app = ranked();
    app.failDream = true;
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[2] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 39" });

    await user.keyboard("s");

    expect(
      await screen.findByText("Dream file not saved: the encrypted store failed."),
    ).toBeInTheDocument();
    expect(rows[2]?.querySelector('[data-part="meta"]')).not.toHaveTextContent("dream file");
    expect(screen.getByRole("button", { name: "Dream file" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
});

describe("the Watcher", () => {
  it("shows five skeleton rows while a manual run is in flight, then the new list", async () => {
    const app = ranked();
    app.runGate = deferred<number>();
    app.afterRun = [offer(50, { score: 91, score_band: "high" })];
    const user = userEvent.setup();
    renderApp(app);
    await listbox();

    const button = screen.getByRole("button", { name: "Run the Watcher now" });
    expect(button).toHaveTextContent("RUN WATCHER");
    await user.click(button);

    const skeleton = await screen.findByTestId("skeleton-rows");
    expect(skeleton.querySelectorAll("[data-skeleton-row]")).toHaveLength(5);
    expect(skeleton.querySelector("[data-skeleton-row]")?.className).toContain(
      "grid-cols-[var(--spacing-tab)_1fr_auto]",
    );
    expect(skeleton.querySelectorAll(".bg-surface-card").length).toBeGreaterThan(0);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(button).toBeDisabled();
    expect(app.log).toContain("POST /api/watcher/run");

    await act(async () => app.runGate?.resolve(200));

    const rows = within(await listbox()).getAllByRole("option");
    expect(rows.map((row) => row.id)).toEqual(["offer-50"]);
    expect(button).toBeEnabled();
    expect(screen.queryByRole("alert")).toBeNull(); // no error line, and no toast
    expect(within(screen.getByRole("banner")).getByRole("status")).toHaveTextContent(
      "Watcher finished.",
    );
  });

  it("names a busy Watcher in a banner at the top of the main pane", async () => {
    const app = ranked();
    app.runGate = deferred<number>();
    const user = userEvent.setup();
    renderApp(app);
    await listbox();

    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));
    await act(async () => app.runGate?.resolve(409));

    const masthead = screen.getByRole("banner");
    const busy = "Watcher not run: a run is in progress; retry in a minute.";
    const alert = await within(screen.getByRole("main")).findByRole("alert");
    expect(alert).toHaveTextContent(busy);
    expect(within(masthead).queryByRole("alert")).toBeNull();
    expect(within(masthead).getByRole("status")).toHaveTextContent(""); // only the banner says it
    expect(within(await listbox()).getAllByRole("option")).toHaveLength(5);
  });
});

describe("the empty state", () => {
  it("says no fresh Offers and gives the last run in Paris time, with no call to action", async () => {
    renderApp(fakeApp([], { lastRun: "2026-09-25T06:00:00Z" }));

    const main = screen.getByRole("main");
    expect(
      await within(main).findByText("No fresh Offers this morning. Watcher runs at 6am and 6pm."),
    ).toBeInTheDocument();
    expect(await within(main).findByText("Last run: 2026-09-25 08:00")).toBeInTheDocument();
    expect(within(main).queryByRole("button")).toBeNull();
    expect(screen.getByText("0 · sorted by score")).toBeInTheDocument();
  });

  it("says never before any run", async () => {
    renderApp(fakeApp([]));

    expect(await screen.findByText("Last run: never")).toBeInTheDocument();
  });

  it("formats in Europe/Paris across the winter change", () => {
    expect(parisTime("2026-12-01T06:00:00Z")).toBe("2026-12-01 07:00");
    expect(parisTime("not a time")).toBeNull();
  });
});

describe("review fixes", () => {
  it("clears the pane on a new pick and drops a late answer for the earlier one", async () => {
    const app = ranked();
    const gateA = deferred<void>();
    app.detailGates.set(41, gateA);
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[2] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 39" });

    await user.click(rows[0] as HTMLElement); // A: its answer waits
    expect(within(screen.getByRole("main")).queryByRole("heading", { level: 2 })).toBeNull(); // old detail gone
    await user.click(rows[1] as HTMLElement); // B
    await screen.findByRole("heading", { level: 2, name: "Role 40" });
    await act(async () => gateA.resolve());

    expect(within(screen.getByRole("main")).getByRole("heading", { level: 2 })).toHaveTextContent("Role 40");
  });

  it("names a failed detail read inline", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    app.offers = app.offers.filter((row) => row.display_no !== 40);

    await user.click(rows[1] as HTMLElement);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Offer not loaded: no Offer has this id or number.",
    );
  });

  it("never lets a late failure undo a later success", async () => {
    const app = ranked();
    const first = deferred<boolean>();
    const second = deferred<boolean>();
    app.dreamGates = [first, second];
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[2] as HTMLElement); // not a dream
    await screen.findByRole("heading", { level: 2, name: "Role 39" });

    await user.keyboard("s"); // on
    await user.keyboard("s"); // off
    await act(async () => second.resolve(false)); // off is stored
    await act(async () => first.resolve(true)); // the earlier save fails, late

    const meta = rows[2]?.querySelector('[data-part="meta"]');
    expect(meta).not.toHaveTextContent("dream file");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(app.bodies).toEqual([{ is_dream: true }, { is_dream: false }]);
  });

  it("ignores a stale success too, keeping the latest pick", async () => {
    const app = ranked();
    const first = deferred<boolean>();
    const second = deferred<boolean>();
    app.dreamGates = [first, second];
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[2] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 39" });

    await user.keyboard("ss");
    await act(async () => second.resolve(true)); // the latest (off) fails: back to on
    await act(async () => first.resolve(false)); // the stale success (on) is ignored

    expect(rows[2]?.querySelector('[data-part="meta"]')).toHaveTextContent("dream file");
    expect(await screen.findByRole("alert")).toHaveTextContent("Dream file not saved");
  });

  it("toggles the dream of a selected Offer that is not in the queue, from its detail", async () => {
    const app = ranked();
    app.offers = [...app.offers, offer(77, { company: "Hidden Co" })];
    const shown = app.offers.filter((row) => row.display_no !== 77);
    const api = { ...morningApi(app.fetcher), list: () => Promise.resolve(shown) };
    const { result } = renderHook(() => useMorningList(api));
    await waitFor(() => expect(result.current.offers).toHaveLength(5));

    act(() => result.current.select(77));
    await waitFor(() => expect(result.current.detail?.display_no).toBe(77));
    act(() => result.current.toggleDream());

    expect(result.current.detail?.is_dream).toBe(true);
    await waitFor(() => expect(app.log).toContain("PUT /api/offers/77/dream"));
    await waitFor(() => expect(result.current.detail?.is_dream).toBe(true));
    expect(app.bodies).toEqual([{ is_dream: true }]);
  });

  it("re-reads the selected Offer after a run, or clears it when it left the queue", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[1] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 40" });

    app.afterRun = app.offers.map((row) =>
      row.display_no === 40 ? { ...row, title: "Role 40, revised" } : row,
    );
    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));
    expect(
      await screen.findByRole("heading", { level: 2, name: "Role 40, revised" }),
    ).toBeInTheDocument();
    expect(app.log.filter((line) => line === "GET /api/offers/40")).toHaveLength(2);

    app.afterRun = app.offers.filter((row) => row.display_no !== 40);
    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));
    await waitFor(() => expect(within(screen.getByRole("main")).queryByRole("heading", { level: 2 })).toBeNull());
    const after = within(await listbox()).getAllByRole("option");
    expect(after).toHaveLength(4);
    expect(after.every((row) => row.getAttribute("aria-selected") === "false")).toBe(true);
  });

  it("shows a run's remedy inline and still re-reads the queue", async () => {
    const app = ranked();
    app.runStatus = "degraded_auth";
    app.runRemedy = "the mailbox refused the login";
    const user = userEvent.setup();
    renderApp(app);
    await listbox();
    const before = app.log.filter((line) => line === "GET /api/offers").length;

    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));

    expect(await within(screen.getByRole("main")).findByRole("alert")).toHaveTextContent(
      "Watcher: the mailbox refused the login.",
    );
    const status = within(screen.getByRole("banner")).getByRole("status");
    expect(status).toHaveTextContent(/^$/); // the failed run is in the banner only (2.9)
    await waitFor(() =>
      expect(app.log.filter((line) => line === "GET /api/offers").length).toBe(before + 1),
    );
  });

  it("names a run that ended badly without a remedy", async () => {
    const app = ranked();
    app.runStatus = "failed";
    const user = userEvent.setup();
    renderApp(app);
    await listbox();

    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));

    expect(await within(screen.getByRole("main")).findByRole("alert")).toHaveTextContent(
      "Watcher: the run ended failed; check the app's output.",
    );
  });

  it("says a run is running in the polite status line", async () => {
    const app = ranked();
    app.runGate = deferred<number>();
    const user = userEvent.setup();
    renderApp(app);
    await listbox();
    const status = within(screen.getByRole("banner")).getByRole("status");
    expect(status).toHaveTextContent(/^$/);

    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));

    expect(status).toHaveTextContent("Watcher running…");
    await act(async () => app.runGate?.resolve(200));
    await waitFor(() => expect(status).toHaveTextContent("Watcher finished."));
  });

  it("shows a failed list read in the rail, never as the empty state", async () => {
    const app = ranked();
    app.failList = true;
    renderApp(app);

    const rail = screen.getByRole("complementary", { name: "Offer rail" });
    expect(await within(rail).findByRole("alert")).toHaveTextContent(
      "Offers not loaded: the encrypted store failed.",
    );
    expect(screen.queryByText(/No fresh Offers/)).toBeNull();
    expect(within(rail).queryByText(/sorted by score/)).toBeNull();
  });

  it("hides the count while the queue loads", () => {
    const app = ranked();
    renderApp(app);

    expect(screen.queryByText(/sorted by score/)).toBeNull();
  });

  it("acts with `s` on the selected row even when focus sits on another option", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = within(await listbox()).getAllByRole("option");
    await user.click(rows[2] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 39" });
    await user.keyboard("{ArrowDown}");
    expect(rows[3]).toHaveFocus();

    await user.keyboard("s");

    await waitFor(() => expect(app.log).toContain("PUT /api/offers/39/dream"));
    expect(app.log).not.toContain("PUT /api/offers/29/dream");
  });

  it("omits the last-run line when its time cannot be read", async () => {
    const app = fakeApp([], { lastRun: "2026-09-25T06:00:00Z" });
    app.rawFinishedAt = "not a time";
    renderApp(app);

    expect(await screen.findByText(/No fresh Offers/)).toBeInTheDocument();
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
    expect(screen.queryByText(/Last run/)).toBeNull();
  });

  it("omits the last-run line when the Watcher state cannot be read", async () => {
    const app = fakeApp([]);
    app.failWatcher = true;
    renderApp(app);

    expect(await screen.findByText(/No fresh Offers/)).toBeInTheDocument();
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));
    expect(screen.queryByText(/Last run/)).toBeNull();
  });
});
