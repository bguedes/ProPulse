/**
 * Quick fix QF-1: Offers hidden as lines of a job-alert digest's layout are in no list. The
 * morning list says how many in one plain line, apart from the below-threshold count, and the
 * detail (its deep link) still serves a hidden Offer, saying it is hidden.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import type { Fetcher } from "../src/api/http";
import { listOffersPage } from "../src/api/offers";
import { CHROME_HIDDEN_LABEL, chromeHiddenLine, offerHiddenLine } from "../src/copy/offers";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

function listing(meta: unknown): Fetcher {
  return () =>
    Promise.resolve(
      new Response(JSON.stringify({ ok: true, error: null, meta, data: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
}

describe("the hidden digest lines", () => {
  it("are counted in one plain status line when the server hid some", async () => {
    const app = fakeApp([offer(41)]);
    app.chromeHidden = 2;
    renderApp(app);

    const notice = await screen.findByRole("status", { name: CHROME_HIDDEN_LABEL });
    expect(notice).toHaveTextContent(chromeHiddenLine(2));
    expect(notice).toHaveTextContent("offer list --hidden");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("say nothing when none is hidden", async () => {
    renderApp(fakeApp([offer(41)]));

    await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(screen.queryByRole("status", { name: CHROME_HIDDEN_LABEL })).toBeNull());
  });

  it("are read from meta.chrome_hidden, 0 when absent, and a bad count is unreadable", async () => {
    await expect(listOffersPage(listing({ hidden: 3, chrome_hidden: 2 }))).resolves.toEqual({
      offers: [],
      chromeHidden: 2,
      autoPause: null,
    });
    await expect(listOffersPage(listing({ hidden: 3 }))).resolves.toEqual({
      offers: [],
      chromeHidden: 0,
      autoPause: null,
    });
    await expect(listOffersPage(listing({ chrome_hidden: -1 }))).rejects.toThrow();
    await expect(listOffersPage(listing({ chrome_hidden: "2" }))).rejects.toThrow();
  });

  it("leave a hidden Offer's detail readable, saying it is hidden and how to show it again", async () => {
    const app = fakeApp([offer(9, { is_hidden: true, description: null })]);
    renderApp(app);
    const list = await screen.findByRole("listbox", { name: "Offers" });
    await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(1));

    await userEvent.setup().click(within(list).getByRole("option"));

    const main = screen.getByRole("main");
    await waitFor(() => expect(main).toHaveTextContent(offerHiddenLine(9)));
    expect(main).toHaveTextContent("offer unhide 9");
  });
});
