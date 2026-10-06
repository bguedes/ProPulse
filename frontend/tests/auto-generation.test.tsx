/**
 * Story 9.4: the morning list tags an Offer generated overnight `prête à relire` (or `génération
 * échouée`), from the server's `auto_review`, and says once why overnight generation is paused.
 * Reading the list starts nothing.
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { listOffersPage } from "../src/api/offers";
import { autoPauseLine, rowName } from "../src/copy/offers";
import { morningApi } from "../src/offers/useMorningList";
import { fakeApp, type FakeApp, offer } from "./morning-support";
import { fakeSettings, greenOnboarding, osColourScheme } from "./support";

function renderApp(app: FakeApp) {
  osColourScheme(false);
  return render(
    <App onboarding={greenOnboarding()} settings={fakeSettings(null)} morning={morningApi(app.fetcher)} />,
  );
}

async function rows(count: number): Promise<HTMLElement[]> {
  const list = await screen.findByRole("listbox", { name: "Offers" });
  await waitFor(() => expect(within(list).queryAllByRole("option").length).toBe(count));
  return within(list).getAllByRole("option");
}

describe("the rail's overnight tag", () => {
  it("shows prête à relire as French text, named in the row's accessible name", async () => {
    const app = fakeApp([offer(7, { auto_review: "ready_to_review" }), offer(8)]);
    renderApp(app);
    const [first, second] = (await rows(2)) as [HTMLElement, HTMLElement];

    const tag = first.querySelector('[data-part="auto-review"]');
    expect(tag).toHaveTextContent("prête à relire");
    expect(tag).toHaveAttribute("lang", "fr");
    expect(tag).toHaveAttribute("data-auto-review", "ready_to_review");
    expect(tag?.closest('[data-part="meta"]')).not.toBeNull();
    expect(first.getAttribute("aria-label")).toMatch(/, prête à relire$/);
    expect(second.querySelector('[data-part="auto-review"]')).toBeNull();
  });

  it("shows génération échouée for an automatic job that did not end well", async () => {
    const app = fakeApp([offer(7, { auto_review: "generation_failed" })]);
    renderApp(app);
    const [first] = (await rows(1)) as [HTMLElement];

    expect(first.querySelector('[data-part="auto-review"]')).toHaveTextContent("génération échouée");
    expect(first.getAttribute("aria-label")).toMatch(/, génération échouée$/);
  });

  it.each([
    ["ready_to_check", "prête à relire · à vérifier"],
    ["ready_unchecked_answers", "prête à relire · réponses non vérifiées"],
    ["no_version_kept", "génération sans version retenue"],
  ] as const)("shows %s as %s", async (state, text) => {
    const app = fakeApp([offer(7, { auto_review: state })]);
    renderApp(app);
    const [first] = (await rows(1)) as [HTMLElement];

    expect(first.querySelector('[data-part="auto-review"]')).toHaveTextContent(text);
  });

  it("starts nothing: the list and the selection send only reads", async () => {
    const app = fakeApp([offer(7, { auto_review: "ready_to_review" })]);
    renderApp(app);
    await rows(1);
    await waitFor(() => expect(app.log).toContain("GET /api/watcher"));

    expect(app.log.filter((line) => !line.startsWith("GET "))).toEqual([]);
  });

  it("names both tags in the spoken row", () => {
    const base = { displayNo: 3, company: "Acme", title: "Architect", ageLabel: "2h", score: 81 };
    expect(rowName({ ...base, isDream: false, isAging: false, autoReview: "ready_to_review" })).toMatch(
      /prête à relire$/,
    );
    expect(rowName({ ...base, isDream: false, isAging: false, autoReview: null })).not.toMatch(/relire/);
  });
});

describe("the pause notice", () => {
  it("says once that a hosted role pauses overnight generation", async () => {
    const app = fakeApp([offer(7)]);
    app.autoGeneration = { reason: "hosted_role", role: "CV_ADAPTER" };
    renderApp(app);
    await rows(1);

    const notice = await screen.findByRole("status", { name: "Génération automatique en pause" });
    expect(notice).toHaveTextContent(
      "Génération automatique en pause : l'adaptation du CV utilise un modèle hébergé. " +
        "Pour reprendre, route ce rôle vers un modèle local dans models.toml, ou PROPULSE_AUTO_GENERATE_HOSTED=1.",
    );
    expect(notice).toHaveAttribute("lang", "fr");
    expect(screen.getAllByRole("status", { name: "Génération automatique en pause" })).toHaveLength(1);
  });

  it("names the month's cost cap and how it lifts", () => {
    expect(autoPauseLine({ reason: "cost_cap_month" })).toMatch(/plafond de coût/);
    expect(autoPauseLine({ reason: "cost_cap_month" })).toMatch(/mois prochain/);
  });

  it("names an unknown role as the server sent it", () => {
    expect(autoPauseLine({ reason: "hosted_role", role: "NEW_ROLE" })).toMatch(/: NEW_ROLE utilise/);
  });

  it("is not shown while the list read fails, and comes back with the list", async () => {
    const app = fakeApp([offer(7)]);
    app.autoGeneration = { reason: "cost_cap_month" };
    app.failList = true;
    renderApp(app);

    const retry = await screen.findByRole("button", { name: /retry/i });
    expect(screen.queryByRole("status", { name: "Génération automatique en pause" })).toBeNull();

    app.failList = false;
    await userEvent.setup().click(retry);

    await screen.findByRole("status", { name: "Génération automatique en pause" });
  });

  it("shows nothing when the feature runs", async () => {
    const app = fakeApp([offer(7)]);
    renderApp(app);
    await rows(1);
    expect(screen.queryByRole("status", { name: "Génération automatique en pause" })).toBeNull();
  });
});

describe("the list's reading", () => {
  function page(meta: unknown, data: unknown[] = []) {
    const body = JSON.stringify({ ok: true, data, error: null, meta });
    return () => Promise.resolve(new Response(body, { status: 200, headers: { "Content-Type": "application/json" } }));
  }

  it("reads the pause, absent or null as none", async () => {
    expect((await listOffersPage(page({}))).autoPause).toBeNull();
    expect((await listOffersPage(page({ auto_generation: null }))).autoPause).toBeNull();
    expect((await listOffersPage(page({ auto_generation: { reason: "cost_cap_month" } }))).autoPause).toEqual({
      reason: "cost_cap_month",
    });
  });

  it("refuses a pause or a tag it does not know", async () => {
    await expect(listOffersPage(page({ auto_generation: { reason: "hosted_role" } }))).rejects.toThrow();
    await expect(listOffersPage(page({}, [{ ...offer(1), auto_review: "maybe" }]))).rejects.toThrow();
  });
});
