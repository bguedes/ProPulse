/**
 * Each dashboard error is a banner at its point of failure, with its natural retry (story 2.9).
 * The onboarding sites (the gate's `Check again`, the CV panel's `Import`) are pinned in
 * onboarding.test.tsx.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import type { SettingsApi } from "../src/theme/useTheme";
import { morningApi } from "../src/offers/useMorningList";
import { deferred, fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function renderApp(app: FakeApp, settings: SettingsApi = fakeSettings(null)) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={settings} morning={morningApi(app.fetcher)} />,
  );
}

function ranked(): FakeApp {
  return fakeApp([
    offer(41, { score: 94, score_band: "high" }),
    offer(40, { score: 87, score_band: "high" }),
  ]);
}

function count(app: FakeApp, line: string): number {
  return app.log.filter((entry) => entry === line).length;
}

async function options(): Promise<HTMLElement[]> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBeGreaterThan(0));
  return within(list).getAllByRole("option");
}

describe("retry at the point of failure", () => {
  it("reads the list again from the rail's banner", async () => {
    const app = ranked();
    app.failList = true;
    const user = userEvent.setup();
    renderApp(app);
    const rail = screen.getByRole("complementary", { name: "Offer rail" });
    const alert = await within(rail).findByRole("alert");
    expect(alert).toHaveTextContent("Offers not loaded: the encrypted store failed.");

    app.failList = false;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await options()).toHaveLength(2);
    expect(within(rail).queryByRole("alert")).toBeNull();
    expect(count(app, "GET /api/offers")).toBe(2);
  });

  it("reads the detail again from the main pane's banner", async () => {
    const app = ranked();
    const user = userEvent.setup();
    renderApp(app);
    const rows = await options();
    const kept = app.offers;
    app.offers = kept.filter((row) => row.display_no !== 40);
    await user.click(rows[1] as HTMLElement);
    const alert = await within(screen.getByRole("main")).findByRole("alert");
    expect(alert).toHaveTextContent("Offer not loaded: no Offer has this id or number.");

    app.offers = kept;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("heading", { level: 2, name: "Role 40" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(count(app, "GET /api/offers/40")).toBe(2);
  });

  it("re-toggles the dream flag from its banner", async () => {
    const app = ranked();
    app.failDream = true;
    const user = userEvent.setup();
    renderApp(app);
    const rows = await options();
    await user.click(rows[1] as HTMLElement);
    await screen.findByRole("heading", { level: 2, name: "Role 40" });
    await user.keyboard("s");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Dream file not saved");
    expect(rows[1]?.querySelector('[data-part="meta"]')).not.toHaveTextContent("dream file");

    app.failDream = false;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() =>
      expect(rows[1]?.querySelector('[data-part="meta"]')).toHaveTextContent("dream file"),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(app.bodies).toEqual([{ is_dream: true }, { is_dream: true }]);
  });

  it("runs the Watcher again from the banner at the top of the main pane", async () => {
    const app = ranked();
    app.runGate = deferred<number>();
    const user = userEvent.setup();
    renderApp(app);
    await options();
    await user.click(screen.getByRole("button", { name: "Run the Watcher now" }));
    await act(async () => app.runGate?.resolve(409));
    const main = screen.getByRole("main");
    const alert = await within(main).findByRole("alert");
    expect(main.firstElementChild).toContainElement(alert);
    expect(within(screen.getByRole("banner")).queryByRole("alert")).toBeNull();

    app.runGate = null;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(count(app, "POST /api/watcher/run")).toBe(2));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(within(screen.getByRole("banner")).getByRole("status")).toHaveTextContent(
      "Watcher finished.",
    );
  });

  it("saves the colour mode again from the banner at the top of the main pane", async () => {
    const app = ranked();
    const settings = fakeSettings(null, { failSaves: true });
    const user = userEvent.setup();
    renderApp(app, settings);
    await options();
    await user.click(screen.getByRole("button", { name: /switch to/ }));
    const main = screen.getByRole("main");
    const alert = await within(main).findByRole("alert");
    expect(alert).toHaveTextContent("Colour mode not saved");
    expect(main.firstElementChild).toContainElement(alert);

    const stored: string[] = [];
    settings.save = (theme) => {
      stored.push(theme);
      return Promise.resolve({ theme });
    };
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
    expect(stored).toEqual(["lamplight"]);
    expect(document.documentElement.dataset["theme"]).toBe("lamplight");
  });
});
